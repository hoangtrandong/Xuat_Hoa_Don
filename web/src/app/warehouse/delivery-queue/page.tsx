"use client";
// src/app/warehouse/delivery-queue/page.tsx
import { useEffect, useState } from "react";
import {
  ClipboardList, Package, CheckCircle2, Truck, Printer,
} from "lucide-react";
import PageHeader from "@/components/ui/PageHeader";
import StatCard from "@/components/ui/StatCard";
import DataTable, { Column } from "@/components/ui/DataTable";
import Badge from "@/components/ui/Badge";
import Drawer from "@/components/ui/Drawer";
import { API_URL, apiFetch } from "@/lib/api";
import { splitCartons, formatCartonBox, formatNumber, formatDateTime } from "@/lib/format";
import DeliveryDispatchPrintModal from "@/components/delivery-requests/DeliveryDispatchPrintModal";

type DeliveryRequest = {
  id: number;
  code: string;
  warehouse_id: number;
  vehicle_plate_number?: string | null;
  driver_name?: string | null;
  route_code?: string | null;
  planned_weight_kg?: number | null;
  status: "DRAFT" | "SUBMITTED" | "RECEIVED" | "COMPLETED" | "CANCELLED";
  note: string | null;
  created_by: string | null;
  submitted_at: string | null;
  received_at: string | null;
  completed_at: string | null;
  created_at: string;
  items: {
    id: number;
    product_id: number;
    sku: string;
    product_name: string;
    unit_name?: string | null;
    boxes_per_carton: number;
    quantity: number;
    requested_quantity_raw: string | null;
    available_quantity: number;
    shortage_quantity: number;
    allocations?: {
      allocated_quantity: number;
      allocation_sequence: number;
      allocation_strategy: string;
      lot_id?: number | null;
      location_id?: number | null;
      location_code?: string | null;
      lot_number?: string | null;
      expiry_date?: string | null;
    }[];
    planned_allocations?: {
      location_code?: string | null;
      location_id?: number | null;
      lot_id?: number | null;
      lot_number?: string | null;
      expiry_date?: string | null;
      quantity: number;
      allocation_strategy?: string;
    }[] | null;
  }[];
};

const statusLabel: Record<string, string> = {
  DRAFT: "Chờ duyệt",
  SUBMITTED: "Chờ xuất kho",
  RECEIVED: "Chờ xuất kho",
  COMPLETED: "Đã xuất kho",
  CANCELLED: "Đã hủy yêu cầu",
};

const statusVariant: Record<string, "default" | "info" | "warning" | "success" | "danger"> = {
  DRAFT: "default",
  SUBMITTED: "warning",
  RECEIVED: "warning",
  COMPLETED: "success",
  CANCELLED: "danger",
};

export default function DeliveryQueuePage() {
  const [allRows, setAllRows] = useState<DeliveryRequest[]>([]);
  const [selected, setSelected] = useState<DeliveryRequest | null>(null);
  const [selectedDetail, setSelectedDetail] = useState<DeliveryRequest | null>(null);
  const [locationCodes, setLocationCodes] = useState<Record<number, string>>({});
  const [warehouseNames, setWarehouseNames] = useState<Record<number, string>>({});
  const [pickedRowKeys, setPickedRowKeys] = useState<Set<string>>(new Set());
  const [detailLoading, setDetailLoading] = useState(false);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [loading, setLoading] = useState(false);

  const [tab, setTab] = useState<"PENDING" | "COMPLETED">("PENDING");
  const [printModalOpen, setPrintModalOpen] = useState(false);

  // Polling mỗi 5s để cập nhật trạng thái thời gian thực.
  useEffect(() => {
    const timer = window.setInterval(() => {
      void load();
    }, 5000);
    return () => window.clearInterval(timer);
  }, []);

  async function load() {
    try {
      const response = await apiFetch(`${API_URL}/delivery-requests/`);
      if (!response.ok) throw new Error("Không thể tải hàng đợi yêu cầu.");
      const data: DeliveryRequest[] = await response.json();
      const sorted = data.sort((a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime());
      setAllRows(sorted);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Không thể tải dữ liệu.");
    }
  }

  useEffect(() => {
    void load();
  }, []);

  useEffect(() => {
    apiFetch(`${API_URL}/inventory/warehouses/`)
      .then((res) => (res.ok ? res.json() : []))
      .then((whs: Array<{ id: number; code: string; name: string }>) => {
        if (Array.isArray(whs)) {
          setWarehouseNames(Object.fromEntries(whs.map((w) => [w.id, `${w.code} - ${w.name}`])));
        }
      })
      .catch(() => {});
  }, []);

  async function transition(id: number, action: "complete" | "cancel") {
    setError(""); setMessage(""); setLoading(true);
    try {
      const response = await apiFetch(`${API_URL}/delivery-requests/${id}/${action}`, { method: "POST" });
      const result = await response.json().catch(() => ({})) as { detail?: string };
      if (!response.ok) {
        const actionStr = action === "complete" ? "xuất kho" : "hủy";
        throw new Error(result.detail ?? `Không thể ${actionStr} yêu cầu.`);
      }
      const successMsg =
        action === "complete"
          ? "Đã xác nhận xuất kho hoàn tất, tồn kho đã trừ và Lệnh giao hàng đã chuyển sang Đang đi giao."
          : "Đã hủy yêu cầu thành công.";
      setMessage(successMsg);
      setSelected(null);
      setSelectedDetail(null);
      void load();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Thao tác thất bại.");
    } finally {
      setLoading(false);
    }
  }

  async function openRequest(request: DeliveryRequest) {
      setSelected(request);
      setSelectedDetail(null);
      setLocationCodes({});
      setPickedRowKeys(new Set());
      setDetailLoading(true);
      try {
        const [detailResponse, locationsResponse] = await Promise.all([
          apiFetch(`${API_URL}/delivery-requests/${request.id}`),
          apiFetch(`${API_URL}/inventory/locations/?warehouse_id=${request.warehouse_id}`),
        ]);
        if (!detailResponse.ok || !locationsResponse.ok) throw new Error("Không thể tải chi tiết yêu cầu.");
        const locations = await locationsResponse.json() as Array<{ id: number; code: string }>;
        setLocationCodes(Object.fromEntries(locations.map((location) => [location.id, location.code])));
        setSelectedDetail(await detailResponse.json() as DeliveryRequest);
      } catch (e) {
        setError(e instanceof Error ? e.message : "Không thể tải chi tiết yêu cầu.");
      } finally {
        setDetailLoading(false);
      }
    }

  function displayLocation(code: string | null | undefined, id: number | null | undefined) {
    return code || (id ? locationCodes[id] : null) || "Chưa xác định";
  }

  function formatQuantity(quantity: number, boxesPerCarton?: number | null) {
    const safeQuantity = Number.isFinite(quantity) ? Math.max(0, quantity) : 0;
    const safeBoxesPerCarton = Number.isFinite(boxesPerCarton) && (boxesPerCarton ?? 0) > 1
      ? Math.floor(boxesPerCarton as number)
      : null;
    if (!safeBoxesPerCarton) return `${safeQuantity} hộp`;
    const cartons = Math.floor(safeQuantity / safeBoxesPerCarton);
    const boxes = safeQuantity % safeBoxesPerCarton;
    return `${cartons}T ${boxes}H (${safeQuantity} hộp)`;
  }

  const pendingRows = allRows.filter((r) => r.status === "SUBMITTED" || r.status === "RECEIVED");
  const completedRows = allRows.filter((r) => r.status === "COMPLETED");
  const rows = tab === "PENDING" ? pendingRows : completedRows;
  const pendingSkuCount = pendingRows.reduce((sum, r) => sum + r.items.length, 0);
  const completedTodayCount = completedRows.filter((r) => {
    if (!r.completed_at) return false;
    const d = new Date(r.completed_at);
    const now = new Date();
    return d.toDateString() === now.toDateString();
  }).length;

  const columns: Column<DeliveryRequest>[] = [
    { key: "code", title: "Mã yêu cầu", sortable: true },
    {
      key: "items",
      title: "Số SKU",
      align: "center",
      render: (_, row) => <span className="font-medium">{row.items.length}</span>,
    },
    {
      key: "created_by",
      title: "Người tạo",
      render: (val) => <span className="text-gray-600">{val ? String(val) : "—"}</span>,
    },
    {
      key: "submitted_at",
      title: "Giờ gửi",
      sortable: true,
      render: (_, row) => (
        <span className="text-gray-600 text-xs">
          {row.submitted_at ? formatDateTime(row.submitted_at) : "—"}
        </span>
      ),
    },
    {
      key: "status",
      title: "Trạng thái",
      sortable: true,
      render: (val) => <Badge variant={statusVariant[String(val)] ?? "default"}>{statusLabel[String(val)] ?? String(val)}</Badge>,
    },
  ];
return (
    <div className="space-y-6">
      <PageHeader
        title="Hàng đợi xuất kho"
        subtitle="Xem kế hoạch bốc hàng FEFO, in phiếu soạn hàng và xác nhận xuất kho trong 1 bước"
      />

      {error && <div className="bg-red-50 border border-red-200 text-red-700 rounded-lg px-4 py-3 text-sm">{error}</div>}
      {message && <div className="bg-emerald-50 text-emerald-700 rounded-lg px-4 py-3 text-sm">{message}</div>}

      <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
        <StatCard label="Chờ xuất kho" value={pendingRows.length} icon={<ClipboardList size={20} />} color="bg-amber-50 text-amber-600" />
        <StatCard label="Tổng SKU chờ xuất" value={pendingSkuCount} icon={<Package size={20} />} color="bg-purple-50 text-purple-600" />
        <StatCard label="Đã xuất hôm nay" value={completedTodayCount} icon={<Truck size={20} />} color="bg-sky-50 text-sky-600" />
        <StatCard label="Tổng đã xuất kho" value={completedRows.length} icon={<CheckCircle2 size={20} />} color="bg-emerald-50 text-emerald-600" />
      </div>

      <div className="flex space-x-2 border-b border-gray-200 pb-2">
        <button
          onClick={() => setTab("PENDING")}
          className={`px-4 py-2 text-sm font-medium rounded-t-lg ${tab === "PENDING" ? "bg-blue-50 text-blue-600 border-b-2 border-blue-600" : "text-gray-500 hover:text-gray-700 hover:bg-gray-50"}`}
        >
          Chờ xuất kho ({pendingRows.length})
        </button>
        <button
          onClick={() => setTab("COMPLETED")}
          className={`px-4 py-2 text-sm font-medium rounded-t-lg ${tab === "COMPLETED" ? "bg-blue-50 text-blue-600 border-b-2 border-blue-600" : "text-gray-500 hover:text-gray-700 hover:bg-gray-50"}`}
        >
          Đã xuất kho ({completedRows.length})
        </button>
      </div>

      <DataTable
        data={rows}
        columns={columns}
        searchKeys={["code", "created_by", "note"]}
        searchPlaceholder="Tìm mã yêu cầu, người tạo..."
        onRowClick={openRequest}
        emptyMessage={tab === "PENDING" ? "Không có yêu cầu xuất kho nào đang chờ xử lý" : "Chưa có phiếu xuất kho nào đã hoàn tất"}
      />
<Drawer
        size="5xl"
        open={selected !== null}
        onClose={() => { setSelected(null); setSelectedDetail(null); }}
        title="Chi tiết yêu cầu xuất kho"
        subtitle={selected?.code}
        footer={selected ? (
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => setPrintModalOpen(true)}
                className="inline-flex items-center gap-1.5 rounded border border-slate-300 bg-white px-3 py-1.5 text-xs font-semibold text-slate-800 hover:bg-slate-50"
              >
                <Printer size={13} /> In Phiếu Bốc Xếp
              </button>
              {(selected.status === "SUBMITTED" || selected.status === "RECEIVED") && (
                <button
                  type="button"
                  onClick={() => {
                    if (confirm(`Xác nhận hủy yêu cầu xuất kho ${selected.code}?`)) {
                      void transition(selected.id, "cancel");
                    }
                  }}
                  disabled={loading}
                  className="rounded border border-rose-300 bg-rose-50 px-2.5 py-1.5 text-xs font-semibold text-rose-700 hover:bg-rose-100 disabled:opacity-50"
                >
                  Hủy yêu cầu
                </button>
              )}
            </div>
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => { setSelected(null); setSelectedDetail(null); }}
                className="rounded bg-red-700 hover:bg-red-800 px-3 py-1.5 text-xs font-semibold text-white transition-colors"
              >
                Đóng
              </button>
              {(selected.status === "SUBMITTED" || selected.status === "RECEIVED") && (
                <button
                  type="button"
                  onClick={() => {
                    const summaries = (selectedDetail as any)?.employee_summaries;
                    let confirmText = "Xác nhận hoàn tất xuất kho?";
                    if (summaries && summaries.length > 0) {
                      const totalAmt = summaries.reduce((sum: number, s: any) => sum + Number(s.amount || 0), 0);
                      confirmText = `Xác nhận xuất kho thành công? Hệ thống sẽ trừ kho, tự động ghi nhận ${totalAmt.toLocaleString("vi-VN")} đ vào công nợ của ${summaries.length} NVGH và chuyển DO sang Đang đi giao.`;
                    }
                    if (confirm(confirmText)) {
                      void transition(selected.id, "complete");
                    }
                  }}
                  disabled={loading}
                  className="inline-flex items-center gap-1.5 rounded bg-sky-600 hover:bg-sky-700 px-3.5 py-1.5 text-xs font-semibold text-white transition-colors disabled:cursor-not-allowed disabled:bg-slate-300"
                >
                  <CheckCircle2 size={13} />
                  {loading ? "Đang xử lý..." : "Xác nhận xuất kho"}
                </button>
              )}
            </div>
          </div>
        ) : undefined}
      >
        {selected && (() => {
          const detail = selectedDetail ?? selected;
          const requested = detail.items.reduce((sum, item) => sum + item.quantity, 0);
          const totalCartons = detail.items.reduce((sum, item) => sum + splitCartons(item.quantity, item.boxes_per_carton).cartons, 0);
          const totalLoose = detail.items.reduce((sum, item) => sum + splitCartons(item.quantity, item.boxes_per_carton).looseBoxes, 0);
          const allocated = detail.items.reduce((sum, item) => sum + (item.allocations ?? []).reduce((total, allocation) => total + allocation.allocated_quantity, 0), 0);
          const shortage = detail.items.reduce((sum, item) => sum + item.shortage_quantity, 0);

          // Gom toàn bộ dòng bốc hàng vào 1 bảng phẳng duy nhất, sắp xếp theo Vị trí Bin (A1-01 -> A1-02 -> ...)
          type PickRow = {
            rowKey: string;
            itemId: number;
            sku: string;
            productName: string;
            unitName: string | null;
            boxesPerCarton: number;
            locationCode: string;
            lotNumber: string | null;
            expiryDate: string | null;
            quantity: number;
            statusText: string;
            statusOk: boolean;
          };
          const pickRows: PickRow[] = [];
          for (const item of detail.items) {
            const actuals = item.allocations ?? [];
            const plannedList = item.planned_allocations ?? [];
            if (actuals.length > 0) {
              actuals.forEach((alloc, idx) => {
                pickRows.push({
                  rowKey: `${item.id}-act-${alloc.allocation_sequence}-${idx}`,
                  itemId: item.id,
                  sku: item.sku,
                  productName: item.product_name,
                  unitName: item.unit_name ?? null,
                  boxesPerCarton: item.boxes_per_carton,
                  locationCode: displayLocation(alloc.location_code, alloc.location_id),
                  lotNumber: alloc.lot_number ?? null,
                  expiryDate: alloc.expiry_date ?? null,
                  quantity: alloc.allocated_quantity,
                  statusText: "✓ Đã giữ",
                  statusOk: true,
                });
              });
            } else if (plannedList.length > 0) {
              plannedList.forEach((plan, idx) => {
                const matched = actuals.find(
                  (pick) =>
                    ((plan.location_id != null && pick.location_id === plan.location_id) ||
                      (plan.location_code != null && pick.location_code === plan.location_code)) &&
                    (pick.expiry_date ?? null) === (plan.expiry_date ?? null) &&
                    (plan.lot_id == null || pick.lot_id == null || pick.lot_id === plan.lot_id) &&
                    (plan.lot_number == null || pick.lot_number == null || pick.lot_number === plan.lot_number)
                );
                pickRows.push({
                  rowKey: `${item.id}-plan-${idx}`,
                  itemId: item.id,
                  sku: item.sku,
                  productName: item.product_name,
                  unitName: item.unit_name ?? null,
                  boxesPerCarton: item.boxes_per_carton,
                  locationCode: displayLocation(plan.location_code, plan.location_id),
                  lotNumber: plan.lot_number ?? null,
                  expiryDate: plan.expiry_date ?? null,
                  quantity: plan.quantity,
                  statusText: matched ? "✓ Đã giữ" : "Chưa giữ",
                  statusOk: Boolean(matched),
                });
              });
            } else {
              pickRows.push({
                rowKey: `${item.id}-empty`,
                itemId: item.id,
                sku: item.sku,
                productName: item.product_name,
                unitName: item.unit_name ?? null,
                boxesPerCarton: item.boxes_per_carton,
                locationCode: "Chưa phân bổ",
                lotNumber: null,
                expiryDate: null,
                quantity: item.quantity,
                statusText: "Chưa giữ",
                statusOk: false,
              });
            }
          }
          pickRows.sort((a, b) => a.locationCode.localeCompare(b.locationCode, "vi"));
          const pickedCount = pickRows.filter((r) => pickedRowKeys.has(r.rowKey)).length;

          return (
            <div className="space-y-3 p-3.5">
              {detailLoading && (
                <div className="rounded border border-sky-200 bg-sky-50 px-3 py-1.5 text-xs text-sky-700">
                  Đang tải kế hoạch lấy hàng và tồn giữ...
                </div>
              )}

              {/* Thanh thông tin chuyến & trạng thái (1 dòng gọn) */}
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs">
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                  <span className="font-mono font-bold text-slate-900">{detail.code}</span>
                  <span className="text-slate-600">
                    Kho: <strong className="text-slate-900">{warehouseNames[detail.warehouse_id] || `Kho #${detail.warehouse_id}`}</strong>
                  </span>
                  {detail.vehicle_plate_number && (
                    <span className="text-slate-600">
                      Xe: <strong className="text-slate-900">{detail.vehicle_plate_number}</strong>
                    </span>
                  )}
                  {detail.driver_name && (
                    <span className="text-slate-600">
                      Tài xế: <strong className="text-slate-900">{detail.driver_name}</strong>
                    </span>
                  )}
                  {detail.route_code && (
                    <span className="text-slate-600">
                      Tuyến: <strong className="text-slate-900">{detail.route_code}</strong>
                    </span>
                  )}
                </div>
                <Badge variant={statusVariant[detail.status] ?? "default"}>{statusLabel[detail.status]}</Badge>
              </div>

              {/* 1 thanh KPI gọn duy nhất (tương thích 100% Dark/Light Mode) */}
              <div className="grid grid-cols-3 gap-2 sm:grid-cols-6">
                <div className="rounded border border-slate-200 bg-slate-50 px-2.5 py-1.5">
                  <span className="block text-[10px] font-semibold uppercase text-slate-500">Thùng nguyên</span>
                  <span className="text-sm font-bold text-sky-700">{totalCartons.toLocaleString("vi-VN")} <span className="text-[10px] font-normal">thùng</span></span>
                </div>
                <div className="rounded border border-slate-200 bg-slate-50 px-2.5 py-1.5">
                  <span className="block text-[10px] font-semibold uppercase text-slate-500">SL lẻ</span>
                  <span className="text-sm font-bold text-amber-700">{totalLoose.toLocaleString("vi-VN")} <span className="text-[10px] font-normal">lẻ</span></span>
                </div>
                <div className="rounded border border-slate-200 bg-slate-50 px-2.5 py-1.5">
                  <span className="block text-[10px] font-semibold uppercase text-slate-500">Tổng SL</span>
                  <span className="text-sm font-bold text-slate-900">{requested.toLocaleString("vi-VN")} <span className="text-[10px] font-normal">ĐV</span></span>
                </div>
                <div className="rounded border border-emerald-200 bg-emerald-50 px-2.5 py-1.5">
                  <span className="block text-[10px] font-semibold uppercase text-emerald-700">Đã giữ chỗ</span>
                  <span className="text-sm font-bold text-emerald-800">{allocated.toLocaleString("vi-VN")} <span className="text-[10px] font-normal">ĐV</span></span>
                </div>
                <div className={`rounded border px-2.5 py-1.5 ${shortage > 0 ? "border-rose-300 bg-rose-50" : "border-slate-200 bg-slate-50"}`}>
                  <span className={`block text-[10px] font-semibold uppercase ${shortage > 0 ? "text-rose-700" : "text-slate-500"}`}>Còn thiếu</span>
                  <span className={`text-sm font-bold ${shortage > 0 ? "text-rose-700" : "text-slate-900"}`}>{shortage.toLocaleString("vi-VN")} <span className="text-[10px] font-normal">ĐV</span></span>
                </div>
                <div className="rounded border border-slate-200 bg-slate-50 px-2.5 py-1.5">
                  <span className="block text-[10px] font-semibold uppercase text-slate-500">Đã soạn</span>
                  <span className={`text-sm font-bold ${pickedCount === pickRows.length && pickRows.length > 0 ? "text-emerald-700" : "text-sky-700"}`}>
                    {pickedCount}/{pickRows.length} <span className="text-[10px] font-normal">dòng</span>
                  </span>
                </div>
              </div>

              {detail.note && (
                <div className="rounded border border-slate-200 bg-slate-50 px-3 py-1.5 text-xs text-slate-700">
                  <span className="font-semibold text-slate-500">Ghi chú:</span> {detail.note}
                </div>
              )}

              {(() => {
                const missingSpecItems = detail.items.filter((it) => (it.boxes_per_carton ?? 0) <= 1);
                if (missingSpecItems.length === 0) return null;
                return (
                  <div className="rounded border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-800">
                    <span className="font-bold">Cảnh báo quy cách:</span> Có {missingSpecItems.length} mã sản phẩm chưa đăng ký quy cách (Hộp/Thùng) tại màn hình Sản phẩm DMS:{" "}
                    <span className="font-mono font-semibold">{missingSpecItems.map((it) => it.sku).join(", ")}</span>. Số lượng các mã này đang tính vào hộp lẻ (không quy đổi sang thùng).
                  </div>
                );
              })()}

              {/* 1 Bảng bốc hàng phẳng duy nhất sắp theo Vị trí Bin */}
              <div className="overflow-x-auto rounded-lg border border-slate-300">
                <table className="w-full border-collapse text-left text-xs">
                  <thead>
                    <tr className="bg-slate-100 text-[10px] font-bold uppercase text-slate-600">
                      <th className="w-10 border-b border-slate-300 px-2 py-2 text-center">Soạn</th>
                      <th className="border-b border-slate-300 px-2.5 py-2">Vị trí Bin</th>
                      <th className="border-b border-slate-300 px-2.5 py-2">Sản phẩm</th>
                      <th className="border-b border-slate-300 px-2.5 py-2">Lô / HSD</th>
                      <th className="border-b border-slate-300 px-2.5 py-2 text-right">SL lấy</th>
                      <th className="border-b border-slate-300 px-2.5 py-2 text-right">Trạng thái</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-200 bg-white">
                    {pickRows.map((row) => {
                      const isPicked = pickedRowKeys.has(row.rowKey);
                      return (
                        <tr
                          key={row.rowKey}
                          onClick={() => {
                            setPickedRowKeys((prev) => {
                              const next = new Set(prev);
                              if (next.has(row.rowKey)) next.delete(row.rowKey);
                              else next.add(row.rowKey);
                              return next;
                            });
                          }}
                          className={`cursor-pointer transition-colors ${isPicked ? "bg-emerald-50/50" : "hover:bg-sky-50/40"}`}
                        >
                          <td className="px-2 py-2 text-center">
                            <input
                              type="checkbox"
                              checked={isPicked}
                              onChange={() => {}}
                              aria-label={`Đã soạn ${row.sku}`}
                              className="h-3.5 w-3.5 accent-emerald-600"
                            />
                          </td>
                          <td className="px-2.5 py-2 font-mono font-bold text-sky-700">{row.locationCode}</td>
                          <td className="px-2.5 py-2">
                            <div className={`font-semibold ${isPicked ? "line-through text-slate-400" : "text-slate-900"}`}>{row.productName}</div>
                            <div className="text-[10px] text-slate-500">
                              {row.sku} ·{" "}
                              {row.boxesPerCarton > 1 ? (
                                <>1T = {row.boxesPerCarton} {row.unitName || "đơn vị"}</>
                              ) : (
                                <span className="font-semibold text-amber-600">⚠ Chưa đăng ký quy cách</span>
                              )}
                            </div>
                          </td>
                          <td className="px-2.5 py-2 text-[11px] text-slate-600">
                            <div>{row.lotNumber ?? "—"}</div>
                            {row.expiryDate && (
                              <div className="text-[10px] text-amber-700">
                                HSD: {new Date(row.expiryDate).toLocaleDateString("vi-VN")}
                              </div>
                            )}
                          </td>
                          <td className="px-2.5 py-2 text-right font-bold text-slate-900">
                            {formatCartonBox(row.quantity, row.boxesPerCarton, row.unitName)}
                          </td>
                          <td className="px-2.5 py-2 text-right">
                            <span
                              className={`inline-block rounded px-1.5 py-0.5 text-[10px] font-bold ${
                                row.statusOk ? "bg-emerald-100 text-emerald-800" : "bg-amber-100 text-amber-800"
                              }`}
                            >
                              {row.statusText}
                            </span>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>

              {((selectedDetail as any)?.employee_summaries?.length ?? 0) > 0 && (
                <div className="rounded-lg border border-sky-200 bg-sky-50/50 px-3 py-2 text-xs">
                  <div className="mb-1 flex items-center justify-between">
                    <span className="text-[10px] font-bold uppercase tracking-wide text-sky-800">
                      Ghi nợ NVGH khi hoàn tất xuất kho
                    </span>
                    <span className="text-[10px] font-semibold text-sky-700">
                      {(selectedDetail as any).employee_summaries.length} nhân viên
                    </span>
                  </div>
                  <div className="space-y-1">
                    {(selectedDetail as any).employee_summaries.map((s: any, idx: number) => (
                      <div key={idx} className="flex items-center justify-between border-t border-sky-100 pt-1 first:border-0 first:pt-0">
                        <span className="font-medium text-slate-800">{s.employee_code} ({s.employee_name || "—"})</span>
                        <span className="font-mono font-bold text-slate-900">
                          {Number(s.amount).toLocaleString("vi-VN")} đ
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          );
        })()}
      </Drawer>

      {selected && (
        <DeliveryDispatchPrintModal
          open={printModalOpen}
          onClose={() => setPrintModalOpen(false)}
          request={selectedDetail ?? selected}
          warehouseName={warehouseNames[selected.warehouse_id]}
          locationCodes={locationCodes}
        />
      )}
    </div>
  );
}
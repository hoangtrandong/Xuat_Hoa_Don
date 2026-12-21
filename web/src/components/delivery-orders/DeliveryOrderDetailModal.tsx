"use client";

import { useEffect, useMemo, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  ClipboardCheck,
  Loader2,
  Printer,
  Scissors,
  Split,
  X,
} from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";
import { formatDateTime, formatNumber, splitCartons } from "@/lib/format";
import { useDistributorContext } from "@/lib/distributor-context";
import PartialDeliverySettleModal from "@/components/sales/PartialDeliverySettleModal";

const DO_STATUS_LABELS: Record<string, string> = {
  DRAFT: "Mới tạo (Chờ xếp xe)",
  ASSIGNED: "Đã xếp xe / Chờ xuất kho",
  IN_TRANSIT: "Đang giao hàng",
  DELIVERED: "Giao thành công",
  PARTIAL: "Giao 1 phần",
  FAILED: "Giao thất bại",
  CANCELLED: "Đã hủy",
  OFFSET: "Đã bù Dương kho",
};

function cleanAddress(addr: string | null | undefined): string {
  if (!addr) return "—";
  const parts = addr
    .split(",")
    .map((p) => p.trim())
    .filter(Boolean);
  const deduped: string[] = [];
  for (const p of parts) {
    const prev = deduped[deduped.length - 1];
    if (prev && (prev.toLowerCase() === p.toLowerCase() || p.toLowerCase().startsWith(`${prev.toLowerCase()} `))) {
      deduped[deduped.length - 1] = p.length >= prev.length ? p : prev;
    } else {
      deduped.push(p);
    }
  }
  return deduped.join(", ") || "—";
}

export interface DeliveryOrderSourceRecord {
  id: number;
  delivery_order_id: number;
  order_number: string;
  delivery_request_order_id: number | null;
  order_date: string | null;
  customer_code: string | null;
  customer_name: string | null;
  amount: number;
  total_qty: number;
}

export interface DeliveryOrderItemRecord {
  id: number;
  delivery_order_id: number;
  source_order_number: string | null;
  product_id: number;
  sku: string;
  product_name: string;
  invoice_product_code?: string | null;
  invoice_product_name?: string | null;
  unit_name?: string | null;
  boxes_per_carton: number;
  effective_boxes_per_carton?: number;
  sale_qty?: number;
  promo_qty?: number;
  quantity: number;
  unit_price: number;
  discount_amount?: number;
  amount: number;
}

export interface DeliveryOrderRecord {
  id: number;
  code: string;
  is_master: boolean;
  store_id: number | null;
  store_code: string | null;
  store_name: string | null;
  store_route?: string | null;
  store_phone?: string | null;
  customer_code: string | null;
  customer_name: string | null;
  customer_address: string | null;
  employee_id: number | null;
  employee_code: string | null;
  employee_name: string | null;
  sales_employee_id?: number | null;
  sales_employee_code?: string | null;
  sales_employee_name?: string | null;
  delivery_request_id: number | null;
  delivery_request_code: string | null;
  delivery_request_status?: string | null;
  status: string;
  variance_type?: string;
  approval_status?: string;
  offset_target_do_id?: number | null;
  total_amount: number;
  total_qty: number;
  order_count: number;
  planned_date: string | null;
  delivered_at: string | null;
  pod_image_url: string | null;
  fail_reason: string | null;
  note: string | null;
  created_by: string | null;
  created_at: string;
  updated_at: string;
  suppliers?: string[];
  partial_settled?: boolean;
  settled_order_numbers?: string[];
  sources: DeliveryOrderSourceRecord[];
  items: DeliveryOrderItemRecord[];
}

interface DeliveryOrderDetailModalProps {
  record: DeliveryOrderRecord | null;
  initialSplitNegative?: boolean;
  onClose: () => void;
  onUpdated: (msg: string) => void;
}

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";

export default function DeliveryOrderDetailModal({
  record,
  initialSplitNegative = false,
  onClose,
  onUpdated,
}: DeliveryOrderDetailModalProps) {
  const { effectiveDistributor } = useDistributorContext();
  const [splitMode, setSplitMode] = useState(initialSplitNegative);
  const [splitQtyMap, setSplitQtyMap] = useState<Record<number, number>>({});
  const [splitAsNegativeHold, setSplitAsNegativeHold] = useState(initialSplitNegative);
  const [splitNote, setSplitNote] = useState("");
  const [offsetMode, setOffsetMode] = useState(false);
  const [advanceDOs, setAdvanceDOs] = useState<DeliveryOrderRecord[]>([]);
  const [selectedAdvanceId, setSelectedAdvanceId] = useState<string>("");
  const [failReason, setFailReason] = useState("");
  const [partialSettleOrderNum, setPartialSettleOrderNum] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!offsetMode || !record) return;
    let active = true;
    (async () => {
      try {
        const res = await apiFetch(
          `${API_URL}/delivery-orders?variance_type=POSITIVE_ADVANCE&limit=100`
        );
        if (active && res.ok) {
          const rows: DeliveryOrderRecord[] = await res.json();
          setAdvanceDOs(rows.filter((r) => r.status !== "CANCELLED" && r.id !== record.id));
        }
      } catch {
        // ignore
      }
    })();
    return () => {
      active = false;
    };
  }, [offsetMode, record]);

  // Gộp hàng hóa theo Sản phẩm XHĐ (fallback về SP DMS nếu chưa map) kèm quy cách Thùng/Hộp chuẩn
  const aggregatedSkuRows = useMemo(() => {
    if (!record) return [];
    const map = new Map<
      string,
      {
        key: string;
        product_id: number;
        display_code: string;
        display_name: string;
        dms_sku: string;
        unit_name: string;
        boxes_per_carton: number;
        sale_qty: number;
        promo_qty: number;
        quantity: number;
        unit_price: number;
        gross_amount: number;
        discount_amount: number;
        amount: number;
      }
    >();
    for (const it of record.items) {
      const qty = Number(it.quantity || 0);
      const rawSale = Number(it.sale_qty ?? 0);
      const rawPromo = Number(it.promo_qty ?? 0);
      const saleQty = rawSale === 0 && rawPromo === 0 ? qty : rawSale;
      const promoQty = rawPromo;
      const netAmt = Number(it.amount || 0);
      const discAmt = Number(it.discount_amount || 0);
      const grossAmt = netAmt + discAmt;
      const displayCode = (it.invoice_product_code || it.sku || "").trim();
      const displayName = (it.invoice_product_name || it.product_name || "").trim();
      const bpc = Math.max(1, Number(it.effective_boxes_per_carton || it.boxes_per_carton || 1));
      const gkey = `${displayCode.toUpperCase()}|${it.product_id}`;

      const existing = map.get(gkey);
      if (existing) {
        existing.sale_qty += saleQty;
        existing.promo_qty += promoQty;
        existing.quantity += qty;
        existing.gross_amount += grossAmt;
        existing.discount_amount += discAmt;
        existing.amount += netAmt;
        existing.unit_price =
          existing.sale_qty > 0 ? Math.round(existing.gross_amount / existing.sale_qty) : existing.unit_price;
      } else {
        const uPrice =
          Number(it.unit_price || 0) > 0
            ? Number(it.unit_price)
            : saleQty > 0
            ? Math.round(grossAmt / saleQty)
            : 0;
        map.set(gkey, {
          key: gkey,
          product_id: it.product_id,
          display_code: displayCode,
          display_name: displayName,
          dms_sku: it.sku,
          unit_name: (it.unit_name || "").trim() || "Hộp",
          boxes_per_carton: bpc,
          sale_qty: saleQty,
          promo_qty: promoQty,
          quantity: qty,
          unit_price: uPrice,
          gross_amount: grossAmt,
          discount_amount: discAmt,
          amount: netAmt,
        });
      }
    }
    return Array.from(map.values());
  }, [record]);

  const totalsSummary = useMemo(() => {
    return aggregatedSkuRows.reduce(
      (acc, r) => ({
        saleQty: acc.saleQty + r.sale_qty,
        promoQty: acc.promoQty + r.promo_qty,
        totalQty: acc.totalQty + r.quantity,
        grossAmount: acc.grossAmount + r.gross_amount,
        discountAmount: acc.discountAmount + r.discount_amount,
        netAmount: acc.netAmount + r.amount,
      }),
      { saleQty: 0, promoQty: 0, totalQty: 0, grossAmount: 0, discountAmount: 0, netAmount: 0 }
    );
  }, [aggregatedSkuRows]);

  if (!record) return null;

  async function handleStatusChange(nextStatus: string) {
    if (!record) return;
    if (nextStatus === "FAILED" && !failReason.trim()) {
      setError("Vui lòng nhập lý do giao thất bại.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const res = await apiFetch(`${API_URL}/delivery-orders/${record.id}/status`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          status: nextStatus,
          fail_reason: nextStatus === "FAILED" ? failReason.trim() : undefined,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail ?? "Không thể cập nhật trạng thái DO.");
      onUpdated(`Đã cập nhật Lệnh Giao Hàng ${record.code} sang trạng thái ${nextStatus}.`);
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi cập nhật trạng thái.");
    } finally {
      setBusy(false);
    }
  }

  async function handleUnmerge() {
    if (!record) return;
    if (!window.confirm(`Xác nhận hủy gộp DO Tổng ${record.code} thành ${record.sources.length} DO lẻ?`)) return;
    setBusy(true);
    setError("");
    try {
      const res = await apiFetch(`${API_URL}/delivery-orders/${record.id}/unmerge`, {
        method: "POST",
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail ?? "Không thể hủy gộp DO Tổng.");
      onUpdated(`Đã tách ngược DO Tổng ${record.code} thành ${Array.isArray(data) ? data.length : record.sources.length} DO lẻ.`);
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi hủy gộp.");
    } finally {
      setBusy(false);
    }
  }

  async function handleConfirmSplit() {
    if (!record) return;
    const itemsPayload = Object.entries(splitQtyMap)
      .map(([id, qty]) => ({ item_id: Number(id), move_qty: Number(qty) }))
      .filter((x) => x.move_qty > 0);
    if (itemsPayload.length === 0) {
      setError("Nhập số lượng cần tách cho ít nhất 1 dòng sản phẩm.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const res = await apiFetch(`${API_URL}/delivery-orders/${record.id}/split`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          items: itemsPayload,
          variance_type: splitAsNegativeHold ? "NEGATIVE_HOLD" : "NORMAL",
          note: splitNote.trim() || undefined,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail ?? "Không thể tách Lệnh Giao Hàng.");
      onUpdated(
        splitAsNegativeHold
          ? `Đã tách phần Âm kho (Chờ giao) từ Lệnh ${record.code}.`
          : `Đã tách Lệnh Giao Hàng ${record.code} thành 2 DO nhỏ (giữ nguyên đơn SO gốc).`
      );
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi tách DO.");
    } finally {
      setBusy(false);
    }
  }

  async function handleReleaseNegativeHold() {
    if (!record) return;
    if (!window.confirm(`Xác nhận mở giao Lệnh Âm kho ${record.code} để đẩy xuống kho xuất hàng?`)) return;
    setBusy(true);
    setError("");
    try {
      const res = await apiFetch(`${API_URL}/delivery-orders/${record.id}/release-negative-hold`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail ?? "Không thể mở giao Lệnh Âm kho.");
      onUpdated(`Đã mở giao Lệnh Âm kho ${record.code} sang Sẵn sàng giao.`);
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi mở giao Âm kho.");
    } finally {
      setBusy(false);
    }
  }

  async function handleApproveVariance(approve: boolean) {
    if (!record) return;
    const label = approve ? "DUYỆT" : "TỪ CHỐI";
    if (!window.confirm(`Xác nhận ${label} Lệnh Xuất Dương kho ${record.code}?`)) return;
    setBusy(true);
    setError("");
    try {
      const res = await apiFetch(`${API_URL}/delivery-orders/${record.id}/approve-variance`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ approve }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail ?? "Không thể xử lý duyệt Lệnh Xuất Dương kho.");
      onUpdated(
        approve
          ? `Đã duyệt Lệnh Xuất Dương kho ${record.code}.`
          : `Đã từ chối và hủy Lệnh Xuất Dương kho ${record.code}.`
      );
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi duyệt Lệnh Xuất Dương kho.");
    } finally {
      setBusy(false);
    }
  }

  async function handleOffsetPositive() {
    if (!record || !selectedAdvanceId) {
      setError("Vui lòng chọn Lệnh Xuất Dương kho cần cấn trừ.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const res = await apiFetch(`${API_URL}/delivery-orders/${record.id}/offset-positive`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ advance_do_id: Number(selectedAdvanceId) }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail ?? "Không thể cấn trừ Bù Dương kho.");
      onUpdated(`Đã cấn trừ Bù Dương kho cho Lệnh ${record.code} (không xuất kho).`);
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi Bù Dương kho.");
    } finally {
      setBusy(false);
    }
  }

  async function handleRevertOffset() {
    if (!record) return;
    if (!window.confirm(`Xác nhận hoàn tác Bù Dương kho cho lệnh ${record.code} về trạng thái Mới tạo (Chờ xếp xe)?`)) {
      return;
    }
    setBusy(true);
    setError("");
    try {
      const res = await apiFetch(`${API_URL}/delivery-orders/${record.id}/revert-offset`, {
        method: "POST",
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail ?? "Không thể hoàn tác Bù Dương kho.");
      onUpdated(`Đã hoàn tác Bù Dương kho cho Lệnh ${record.code} về trạng thái Chờ xếp xe.`);
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi hoàn tác Bù Dương kho.");
    } finally {
      setBusy(false);
    }
  }

  function handlePrintDO() {
    if (!record) return;
    const win = window.open("", "_blank", "width=960,height=720");
    if (!win) return;
    const rowsHtml = aggregatedSkuRows
      .map((r, i) => {
        const isCartonUnit = /thùng|thung|carton|ctn/i.test(r.unit_name || "");
        const { cartons: calcCartons, looseBoxes: calcLoose } = splitCartons(r.quantity, r.boxes_per_carton);
        const cartons = r.boxes_per_carton > 1 ? calcCartons : isCartonUnit ? r.quantity : 0;
        const loose = r.boxes_per_carton > 1 ? calcLoose : isCartonUnit ? 0 : r.quantity;
        const promoTag =
          r.sale_qty === 0 && r.promo_qty > 0
            ? ' <span style="background:#dcfce7;color:#166534;padding:1px 4px;border-radius:3px;font-size:10px;font-weight:bold">Hàng KM</span>'
            : "";
        return `<tr>
          <td style="text-align:center">${i + 1}</td>
          <td><b>${r.display_name}</b>${promoTag}<div style="font-size:10px;color:#64748b">Mã: ${r.display_code}</div></td>
          <td style="text-align:center;white-space:nowrap">${r.unit_name}</td>
          <td style="text-align:right;white-space:nowrap">${r.unit_price > 0 ? `${r.unit_price.toLocaleString("vi-VN")} đ` : "—"}</td>
          <td style="text-align:center">${r.sale_qty.toLocaleString("vi-VN")}</td>
          <td style="text-align:center;color:#15803d;font-weight:bold">${r.promo_qty > 0 ? r.promo_qty.toLocaleString("vi-VN") : "—"}</td>
          <td style="text-align:center;font-family:monospace;font-weight:bold;white-space:nowrap">${cartons}/${loose}</td>
          <td style="text-align:right;white-space:nowrap">${r.gross_amount.toLocaleString("vi-VN")} đ</td>
          <td style="text-align:right;color:#dc2626;white-space:nowrap">${r.discount_amount > 0 ? `-${r.discount_amount.toLocaleString("vi-VN")} đ` : "—"}</td>
          <td style="text-align:right;white-space:nowrap"><b>${r.amount.toLocaleString("vi-VN")} đ</b></td>
        </tr>`;
      })
      .join("");
    const sourceNums = record.sources.map((s) => s.order_number).join(", ");
    const nppName = effectiveDistributor?.name || "NHÀ PHÂN PHỐI";
    const nppSub = [
      effectiveDistributor?.tax_code ? `MST: ${effectiveDistributor.tax_code}` : "",
      effectiveDistributor?.code ? `Mã NPP: ${effectiveDistributor.code}` : "",
    ]
      .filter(Boolean)
      .join(" · ");
    const creatorLabel =
      record.created_by && record.created_by.trim().toLowerCase() !== "hệ thống"
        ? record.created_by
        : "(Ký, ghi rõ họ tên)";
    const addrText = cleanAddress(record.customer_address);
    win.document.write(`<!doctype html><html><head><meta charset="utf-8"><title>Phiếu Giao Hàng ${record.code}</title>
      <style>
        body { font-family: Arial, sans-serif; font-size: 12px; color: #111; padding: 20px; }
        .top-bar { display: flex; justify-content: space-between; align-items: flex-start; border-bottom: 2px solid #14263d; padding-bottom: 8px; margin-bottom: 12px; }
        .npp-name { font-size: 14px; font-weight: bold; color: #14263d; text-transform: uppercase; }
        .npp-sub { font-size: 11px; color: #475569; margin-top: 2px; }
        h1 { font-size: 16px; margin: 0 0 8px; text-transform: uppercase; text-align: center; color: #14263d; }
        .meta { margin-bottom: 12px; line-height: 1.6; }
        table { width: 100%; border-collapse: collapse; margin-top: 8px; }
        th, td { border: 1px solid #cbd5e1; padding: 5px 6px; }
        th { background: #f1f5f9; font-size: 11px; }
        .note { margin-top: 8px; font-size: 11px; font-style: italic; color: #475569; }
        .sign { display: flex; justify-content: space-between; margin-top: 32px; text-align: center; }
        .sign div { width: 30%; }
      </style></head><body>
      <div class="top-bar">
        <div>
          <div class="npp-name">${nppName}</div>
          ${nppSub ? `<div class="npp-sub">${nppSub}</div>` : ""}
        </div>
        <div style="text-align:right;font-size:11px;color:#475569">
          <div><b>Số phiếu:</b> ${record.code}</div>
          <div><b>Ngày lập:</b> ${formatDateTime(record.created_at)}</div>
        </div>
      </div>
      <h1>${record.is_master ? "PHIẾU GIAO HÀNG TỔNG (MASTER DO)" : "PHIẾU GIAO HÀNG"}</h1>
      <div class="meta">
        <div><b>Cửa hàng / Khách hàng:</b> ${record.store_name || record.customer_name || "—"} (${record.customer_code || "—"})${record.store_phone ? ` &nbsp;|&nbsp; <b>SĐT:</b> ${record.store_phone}` : ""}</div>
        <div><b>Địa chỉ:</b> ${addrText}</div>
        <div><b>NVGH:</b> ${record.employee_code ? `${record.employee_code} - ${record.employee_name || ""}` : "Chưa phân bổ"} &nbsp;|&nbsp; <b>Phiếu xuất kho:</b> ${record.delivery_request_code || "—"}</div>
        <div><b>Đơn hàng bao gồm (${record.sources.length}):</b> ${sourceNums}</div>
      </div>
      <table>
        <thead><tr><th>TT</th><th>Tên sản phẩm (Mã XHĐ)</th><th>ĐVT</th><th>Đơn giá</th><th>SL Bán</th><th>SL KM</th><th>Tổng giao (Thùng/Lẻ)</th><th>Tiền hàng</th><th>Chiết khấu</th><th>Thực thu (COD)</th></tr></thead>
        <tbody>${rowsHtml}</tbody>
        <tfoot>
          <tr><td colspan="7" style="text-align:right"><b>Tổng tiền hàng</b></td><td colspan="3" style="text-align:right;white-space:nowrap"><b>${totalsSummary.grossAmount.toLocaleString("vi-VN")} đ</b></td></tr>
          <tr><td colspan="7" style="text-align:right;color:#dc2626"><b>Chiết khấu / Giảm giá</b></td><td colspan="3" style="text-align:right;color:#dc2626;white-space:nowrap"><b>${totalsSummary.discountAmount > 0 ? `-${totalsSummary.discountAmount.toLocaleString("vi-VN")} đ` : "0 đ"}</b></td></tr>
          <tr style="background:#f8fafc"><th colspan="4" style="text-align:right">TỔNG THỰC THU (COD)</th><th>${totalsSummary.saleQty.toLocaleString("vi-VN")}</th><th>${totalsSummary.promoQty.toLocaleString("vi-VN")}</th><th>${totalsSummary.totalQty.toLocaleString("vi-VN")}</th><th colspan="3" style="text-align:right;font-size:13px;white-space:nowrap">${totalsSummary.netAmount.toLocaleString("vi-VN")} đ</th></tr>
        </tfoot>
      </table>
      <div class="note">* Hàng khuyến mại không thu tiền; quý khách vui lòng kiểm đếm đủ số lượng Thùng/Lẻ trước khi ký nhận.</div>
      <div class="sign">
        <div><b>Người lập phiếu</b><br><br><br>${creatorLabel}</div>
        <div><b>Nhân viên giao hàng</b><br><br><br>${record.employee_name || "(Ký, ghi rõ họ tên)"}</div>
        <div><b>Khách hàng ký nhận</b><br><br><br>(Ký, ghi rõ họ tên)</div>
      </div>
      <script>window.onload = function(){ window.print(); };</script>
    </body></html>`);
    win.document.close();
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-3">
      <div className="flex max-h-[92vh] w-full max-w-4xl flex-col border border-slate-400 bg-white shadow-lg">
        {/* Header */}
        <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
          <div className="flex items-center gap-2">
            <ClipboardCheck size={17} className="text-red-500" />
            <h2 className="text-xs font-bold uppercase tracking-wide text-white">
              {record.is_master ? `Chi tiết DO Tổng — ${record.code}` : `Chi tiết Lệnh Giao Hàng — ${record.code}`}
            </h2>
          </div>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              onClick={handlePrintDO}
              className="inline-flex items-center gap-1 rounded bg-white/10 px-2 py-1 text-[11px] font-semibold text-white hover:bg-white/20"
            >
              <Printer size={13} />
              In Phiếu Giao Hàng
            </button>
            <button
              type="button"
              onClick={onClose}
              className="rounded p-1 text-white hover:bg-white/10"
            >
              <X size={16} />
            </button>
          </div>
        </div>

        {/* Body */}
        <div className="flex-1 overflow-y-auto">
          {error && (
            <div className="mx-3 mt-2.5 flex items-center gap-2 rounded border border-red-200 bg-red-50 px-2.5 py-1.5 text-xs text-red-700">
              <AlertTriangle size={14} className="shrink-0" />
              <span>{error}</span>
            </div>
          )}

          {/* Thông tin chung */}
          <div className="grid gap-x-3 gap-y-2 border-b border-slate-200 px-3 py-2.5 text-xs sm:grid-cols-2 xl:grid-cols-4">
            <div>
              <span className="block text-[10px] font-semibold text-slate-500">Cửa hàng / Khách hàng</span>
              <span className="font-bold text-slate-800">
                {record.store_name || record.customer_name || "—"}
              </span>
              <div className="text-[10px] text-slate-500">{record.customer_code || "—"}</div>
            </div>
            <div>
              <span className="block text-[10px] font-semibold text-slate-500">NVGH / Phiếu xuất kho</span>
              <span className="font-semibold text-slate-800">
                {record.employee_code ? `${record.employee_code} - ${record.employee_name || ""}` : "Chưa xếp xe"}
              </span>
              <div className="text-[10px] text-slate-500">
                PXK: {record.delivery_request_code || "—"}
              </div>
            </div>
            <div>
              <span className="block text-[10px] font-semibold text-slate-500">Trạng thái / Thời điểm</span>
              <span className="font-bold text-sky-700">
                {record.status === "PARTIAL_DELIVERED"
                  ? record.partial_settled
                    ? "Đã chốt giao 1 phần"
                    : "Giao 1 phần (Chờ chốt SL)"
                  : (DO_STATUS_LABELS[record.status] ?? record.status)}
              </span>
              <div className="text-[10px] text-slate-500">
                Tạo: {formatDateTime(record.created_at)}
              </div>
            </div>
            <div className="text-right">
              <span className="block text-[10px] font-semibold text-slate-500">
                {record.status === "PARTIAL_DELIVERED" && record.partial_settled
                  ? "COD gốc (đã thay thế)"
                  : "Tổng thu hộ (COD)"}
              </span>
              <span
                className={`text-sm font-bold ${
                  record.status === "PARTIAL_DELIVERED" && record.partial_settled
                    ? "line-through text-slate-400"
                    : "text-rose-600"
                }`}
              >
                {formatNumber(record.total_amount)}
              </span>
              <div className="text-[10px] text-slate-500">
                {record.status === "PARTIAL_DELIVERED" &&
                record.partial_settled &&
                (record.settled_order_numbers || []).length > 0
                  ? `→ ${(record.settled_order_numbers || []).join(", ")}`
                  : `${record.order_count} đơn · ${formatNumber(record.total_qty)} SP`}
              </div>
            </div>
          </div>

          {/* Danh sách đơn con */}
          <div className="border-b border-sky-100 bg-sky-50/60 px-3 py-1.5 text-[11px] font-bold uppercase text-sky-800">
            Đơn hàng con nằm trong Lệnh Giao Hàng ({record.sources.length})
          </div>
          <div className="overflow-x-auto border-b border-slate-200 px-3 py-2">
            <div className="flex flex-wrap gap-2">
              {record.sources.map((s) => (
                <div
                  key={s.id}
                  className="inline-flex items-center gap-1.5 rounded border border-slate-200 bg-slate-50 px-2.5 py-1 text-[11px] dark:border-slate-700 dark:bg-slate-800/70"
                >
                  <span className="font-bold text-slate-800 dark:text-slate-100">{s.order_number}</span>
                  <span className="text-slate-500 dark:text-slate-400">
                    ({formatNumber(s.total_qty)} SP · {formatNumber(s.amount)})
                  </span>
                  {["ASSIGNED", "IN_TRANSIT", "PARTIAL_DELIVERED"].includes(record.status) &&
                    !(record.status === "PARTIAL_DELIVERED" && record.partial_settled && record.sources.length === 1) && (
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => setPartialSettleOrderNum(s.order_number)}
                        className="ml-1 rounded border border-amber-400 bg-amber-50 px-1.5 py-0.5 text-[10px] font-semibold text-amber-800 hover:bg-amber-100 disabled:opacity-50 dark:border-amber-500/50 dark:bg-amber-950/50 dark:text-amber-300"
                        title={`Chốt giao 1 phần / Trả toàn bộ riêng cho đơn ${s.order_number}`}
                      >
                        Chốt SL
                      </button>
                    )}
                </div>
              ))}
            </div>
          </div>

          {/* Bảng hàng hóa tổng hợp (hoặc chế độ Tách DO) */}
          <div className="flex items-center justify-between border-b border-sky-100 bg-sky-50/60 px-3 py-1.5">
            <span className="text-[11px] font-bold uppercase text-sky-800">
              {splitMode
                ? "Chọn số lượng cần tách sang DO mới (Giữ nguyên đơn gốc)"
                : `Bảng hàng hóa tổng hợp theo SKU (${aggregatedSkuRows.length} mã hàng)`}
            </span>
            {record.status === "DRAFT" && (
              <button
                type="button"
                onClick={() => {
                  setSplitMode((v) => !v);
                  setSplitQtyMap({});
                  setError("");
                }}
                className="inline-flex items-center gap-1 rounded bg-amber-600 px-2 py-0.5 text-[10px] font-semibold text-white hover:bg-amber-700"
              >
                <Scissors size={11} />
                {splitMode ? "Đóng tách DO" : "Tách DO"}
              </button>
            )}
          </div>

          <div className="overflow-x-auto px-3 py-2">
            {splitMode ? (
              <div className="space-y-2">
                <table className="w-full border-collapse text-left">
                  <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600">
                    <tr>
                      <th className="px-2 py-1">Đơn gốc</th>
                      <th className="px-2 py-1">Mã NPP</th>
                      <th className="px-2 py-1">Sản phẩm</th>
                      <th className="px-2 py-1 text-center">SL Hiện có (Thùng/Lẻ)</th>
                      <th className="px-2 py-1 text-right">Thực thu</th>
                      <th className="px-2 py-1 text-center">SL Tách sang DO mới</th>
                    </tr>
                  </thead>
                  <tbody>
                    {record.items.map((it) => {
                      const isPromoRow =
                        (Number(it.sale_qty || 0) === 0 && Number(it.promo_qty || 0) > 0) ||
                        (Number(it.amount || 0) === 0 && Number(it.unit_price || 0) === 0);
                      const bpc = Number(it.boxes_per_carton || 0);
                      const { cartons: cQty, looseBoxes: lQty } = splitCartons(it.quantity, bpc);
                      return (
                        <tr
                          key={it.id}
                          className="border-b border-slate-100 text-[11px] even:bg-amber-50/40"
                        >
                          <td className="px-2 py-1 font-mono text-[10px] text-slate-500">
                            {it.source_order_number || "—"}
                          </td>
                          <td className="px-2 py-1 font-mono font-semibold text-slate-700">{it.sku}</td>
                          <td className="px-2 py-1 text-slate-800">
                            <span>{it.product_name}</span>
                            {isPromoRow && (
                              <span className="ml-1.5 inline-block rounded bg-emerald-100 px-1.5 py-0.5 text-[9px] font-bold text-emerald-700">
                                Hàng KM
                              </span>
                            )}
                          </td>
                          <td className="px-2 py-1 text-center font-semibold">
                            <div>{formatNumber(it.quantity)}</div>
                            {bpc > 1 && (
                              <div className="text-[9px] font-normal text-slate-500">
                                {cQty}T {lQty > 0 ? `${lQty} lẻ` : ""} (1T={bpc})
                              </div>
                            )}
                          </td>
                          <td className="px-2 py-1 text-right font-medium text-slate-700">
                            {formatNumber(it.amount)}
                          </td>
                          <td className="px-2 py-1 text-center">
                            <input
                              type="number"
                              min={0}
                              max={it.quantity}
                              value={splitQtyMap[it.id] ?? 0}
                              onChange={(e) => {
                                const v = Math.max(0, Math.min(it.quantity, Number(e.target.value) || 0));
                                setSplitQtyMap((prev) => ({ ...prev, [it.id]: v }));
                              }}
                              className="w-20 rounded border border-slate-300 px-1.5 py-0.5 text-center text-xs font-bold"
                            />
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                  {(() => {
                    let moveQtyTotal = 0;
                    let moveAmtTotal = 0;
                    for (const it of record.items) {
                      const mq = Number(splitQtyMap[it.id] ?? 0);
                      if (mq > 0 && it.quantity > 0) {
                        moveQtyTotal += mq;
                        moveAmtTotal += mq === it.quantity
                          ? Number(it.amount || 0)
                          : Math.round((Number(it.amount || 0) * mq / it.quantity) * 100) / 100;
                      }
                    }
                    const remQtyTotal = Math.max(0, Number(record.total_qty || 0) - moveQtyTotal);
                    const remAmtTotal = Math.max(0, Math.round((Number(record.total_amount || 0) - moveAmtTotal) * 100) / 100);
                    return (
                      <tfoot className="border-t border-slate-200 bg-slate-50 text-[10px] font-semibold text-slate-700">
                        <tr>
                          <td colSpan={3} className="px-2 py-1.5">
                            Xem trước: Còn lại DO gốc{" "}
                            <span className="font-bold text-slate-900">
                              {formatNumber(remQtyTotal)} SP · {formatNumber(remAmtTotal)} đ
                            </span>
                          </td>
                          <td colSpan={3} className="px-2 py-1.5 text-right text-amber-800">
                            Tách sang DO mới:{" "}
                            <span className="font-bold">
                              {formatNumber(moveQtyTotal)} SP · {formatNumber(moveAmtTotal)} đ
                            </span>
                          </td>
                        </tr>
                      </tfoot>
                    );
                  })()}
                </table>
                <div className="rounded border border-amber-200 bg-amber-50/70 px-2.5 py-1.5">
                  <label className="flex cursor-pointer items-center gap-2 text-xs font-semibold text-amber-900">
                    <input
                      type="checkbox"
                      checked={splitAsNegativeHold}
                      onChange={(e) => setSplitAsNegativeHold(e.target.checked)}
                      className="h-3.5 w-3.5 rounded border-amber-400 text-amber-600 focus:ring-amber-500"
                    />
                    <span>Tách phần này thành Âm kho (Không xuất kho — treo chờ giao sau)</span>
                  </label>
                </div>
                <div className="flex items-end gap-2">
                  <div className="flex-1">
                    <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                      Ghi chú tách DO
                    </label>
                    <input
                      type="text"
                      value={splitNote}
                      onChange={(e) => setSplitNote(e.target.value)}
                      placeholder="VD: Tách giao xe tải 2..."
                      className={inputCls}
                    />
                  </div>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void handleConfirmSplit()}
                    className="inline-flex items-center gap-1.5 rounded bg-amber-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-amber-700"
                  >
                    {busy ? <Loader2 size={13} className="animate-spin" /> : <Split size={13} />}
                    Xác nhận tách DO
                  </button>
                </div>
              </div>
            ) : (
              <table className="w-full border-collapse text-left">
                <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600">
                  <tr>
                    <th className="px-2 py-1.5">Mã SP XHĐ</th>
                    <th className="px-2 py-1.5">Tên sản phẩm XHĐ</th>
                    <th className="px-2 py-1.5 text-center">ĐVT</th>
                    <th className="px-2 py-1.5 text-right">Đơn giá</th>
                    <th className="px-2 py-1.5 text-center">SL Bán</th>
                    <th className="px-2 py-1.5 text-center text-emerald-700">SL KM</th>
                    <th className="px-2 py-1.5 text-center">Tổng giao (Thùng/Lẻ)</th>
                    <th className="px-2 py-1.5 text-right">Tiền hàng</th>
                    <th className="px-2 py-1.5 text-right">Chiết khấu</th>
                    <th className="px-2 py-1.5 text-right">Thực thu (COD)</th>
                  </tr>
                </thead>
                <tbody>
                  {aggregatedSkuRows.map((r) => {
                    const isCartonUnit = /thùng|thung|carton|ctn/i.test(r.unit_name || "");
                    const { cartons: calcCartons, looseBoxes: calcLoose } = splitCartons(r.quantity, r.boxes_per_carton);
                    const cartons = r.boxes_per_carton > 1 ? calcCartons : isCartonUnit ? r.quantity : 0;
                    const loose = r.boxes_per_carton > 1 ? calcLoose : isCartonUnit ? 0 : r.quantity;
                    const isPromoOnly = r.sale_qty === 0 && r.promo_qty > 0;
                    return (
                      <tr
                        key={r.key}
                        className="border-b border-slate-100 text-[11px] even:bg-amber-50/40 hover:bg-sky-50/50"
                      >
                        <td className="px-2 py-1.5 font-mono font-semibold text-slate-700">
                          {r.display_code}
                        </td>
                        <td className="px-2 py-1.5 text-slate-800">
                          <span>{r.display_name}</span>
                          {isPromoOnly && (
                            <span className="ml-1.5 rounded bg-emerald-100 px-1.5 py-0.5 text-[9px] font-bold text-emerald-700">
                              Hàng KM
                            </span>
                          )}
                        </td>
                        <td className="px-2 py-1.5 text-center font-medium text-slate-600">
                          {r.unit_name || "—"}
                        </td>
                        <td className="px-2 py-1.5 text-right whitespace-nowrap text-slate-700">
                          {r.unit_price > 0 ? formatNumber(r.unit_price) : "—"}
                        </td>
                        <td className="px-2 py-1.5 text-center font-semibold text-slate-700">
                          {formatNumber(r.sale_qty)}
                        </td>
                        <td className="px-2 py-1.5 text-center font-bold text-emerald-700">
                          {r.promo_qty > 0 ? formatNumber(r.promo_qty) : "—"}
                        </td>
                        <td
                          className="px-2 py-1.5 text-center font-mono font-bold text-slate-800"
                          title={`Tổng: ${formatNumber(r.quantity)} ${r.unit_name || "đơn vị"} (Quy cách: ${r.boxes_per_carton} ${r.unit_name || "đơn vị"}/thùng)`}
                        >
                          {cartons}/{loose}
                        </td>
                        <td className="px-2 py-1.5 text-right whitespace-nowrap text-slate-700">
                          {formatNumber(r.gross_amount)}
                        </td>
                        <td className="px-2 py-1.5 text-right whitespace-nowrap text-red-600">
                          {r.discount_amount > 0 ? `-${formatNumber(r.discount_amount)}` : "—"}
                        </td>
                        <td className="px-2 py-1.5 text-right whitespace-nowrap font-bold text-slate-900">
                          {formatNumber(r.amount)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
                <tfoot className="border-t border-slate-200 bg-slate-50 text-[10px] font-semibold text-slate-600">
                  <tr>
                    <td colSpan={4} className="px-2 py-1.5 uppercase">
                      Tổng cộng (Tiền hàng / CK / Thực thu COD)
                    </td>
                    <td className="px-2 py-1.5 text-center font-bold text-slate-800">
                      {formatNumber(totalsSummary.saleQty)}
                    </td>
                    <td className="px-2 py-1.5 text-center font-bold text-emerald-700">
                      {formatNumber(totalsSummary.promoQty)}
                    </td>
                    <td className="px-2 py-1.5 text-center font-bold text-slate-900">
                      {formatNumber(totalsSummary.totalQty)}
                    </td>
                    <td className="px-2 py-1.5 text-right font-semibold text-slate-700">
                      {formatNumber(totalsSummary.grossAmount)}
                    </td>
                    <td className="px-2 py-1.5 text-right font-semibold text-red-600">
                      {totalsSummary.discountAmount > 0
                        ? `-${formatNumber(totalsSummary.discountAmount)}`
                        : "0 đ"}
                    </td>
                    <td className="px-2 py-1.5 text-right text-xs font-bold text-rose-700">
                      {formatNumber(totalsSummary.netAmount)}
                    </td>
                  </tr>
                </tfoot>
              </table>
            )}
          </div>

          {/* Cập nhật trạng thái giao hàng */}
          {["ASSIGNED", "IN_TRANSIT"].includes(record.status) && (
            <div className="border-t border-slate-200 bg-slate-50 px-3 py-2.5 space-y-2">
              <div className="text-[10px] font-bold uppercase text-slate-600">
                Cập nhật kết quả giao hàng
              </div>
              {record.delivery_request_status !== "COMPLETED" ? (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-amber-300 bg-amber-50 px-2.5 py-2 text-xs text-amber-800">
                  <div className="flex items-center gap-2">
                    <AlertTriangle size={14} className="shrink-0 text-amber-600" />
                    <span>
                      Phiếu xuất kho{" "}
                      <strong className="font-mono">{record.delivery_request_code || "—"}</strong>{" "}
                      chưa hoàn tất xuất kho (
                      <strong>
                        {record.delivery_request_status === "SUBMITTED"
                          ? "Chờ thủ kho tiếp nhận"
                          : record.delivery_request_status === "RECEIVED"
                            ? "Thủ kho đang soạn hàng"
                            : record.delivery_request_status === "DRAFT"
                              ? "Nháp (chưa gửi thủ kho)"
                              : record.delivery_request_status || "Chưa xuất kho"}
                      </strong>
                      ). Thủ kho cần xác nhận xuất kho trước khi đi giao — hệ thống sẽ tự chuyển sang{" "}
                      <strong>Đang đi giao</strong> ngay khi xuất kho.
                    </span>
                  </div>
                  {record.status === "IN_TRANSIT" && (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleStatusChange("ASSIGNED")}
                      className="shrink-0 rounded bg-amber-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-amber-700 disabled:bg-slate-300"
                    >
                      Đưa về Chờ xuất kho
                    </button>
                  )}
                </div>
              ) : (
                <div className="flex flex-wrap items-center gap-2">
                  {record.status === "ASSIGNED" && (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleStatusChange("IN_TRANSIT")}
                      className="rounded bg-sky-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-sky-700"
                    >
                      Bắt đầu đi giao
                    </button>
                  )}
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void handleStatusChange("DELIVERED")}
                    className="inline-flex items-center gap-1 rounded bg-emerald-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-emerald-700"
                  >
                    <CheckCircle2 size={13} />
                    Giao thành công
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void handleStatusChange("PARTIAL_DELIVERED")}
                    className="rounded bg-amber-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-amber-700"
                  >
                    Giao 1 phần
                  </button>
                  <div className="flex flex-1 min-w-[200px] items-center gap-1.5">
                    <input
                      type="text"
                      value={failReason}
                      onChange={(e) => setFailReason(e.target.value)}
                      placeholder="Lý do thất bại (nếu giao thất bại)..."
                      className={inputCls}
                    />
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleStatusChange("FAILED")}
                      className="shrink-0 rounded bg-rose-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-rose-700"
                    >
                      Giao thất bại
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
          <div className="flex flex-wrap items-center gap-2">
            {["ASSIGNED", "IN_TRANSIT", "PARTIAL_DELIVERED"].includes(record.status) &&
              !(record.status === "PARTIAL_DELIVERED" && record.partial_settled) &&
              record.sources &&
              record.sources.length === 1 && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => setPartialSettleOrderNum(record.sources[0].order_number)}
                  className="inline-flex items-center gap-1 rounded border border-amber-400 bg-amber-50 px-2.5 py-1 text-xs font-semibold text-amber-800 hover:bg-amber-100 dark:border-amber-500/50 dark:bg-amber-950/50 dark:text-amber-300"
                  title="Nhập SL hàng trả về kho (hoặc trả toàn bộ 100%) để chốt đơn thực giao & tạo phiếu trả kho"
                >
                  Chốt giao 1 phần / Trả toàn bộ
                </button>
              )}
            {record.status === "PARTIAL_DELIVERED" &&
              record.partial_settled &&
              record.sources &&
              record.sources.length > 0 && (
                <>
                  <span className="inline-flex items-center rounded border border-sky-300 bg-sky-50 px-2 py-1 text-[11px] font-semibold text-sky-800 dark:border-sky-500/40 dark:bg-sky-950/40 dark:text-sky-300">
                    Đã chốt giao 1 phần
                    {(record.settled_order_numbers || []).length > 0
                      ? ` → ${(record.settled_order_numbers || []).join(", ")}`
                      : ""}
                  </span>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={async () => {
                      const ordNum = record.sources[0].order_number;
                      if (
                        !window.confirm(
                          `Xác nhận hoàn tác chốt giao 1 phần cho đơn ${ordNum}? Hệ thống sẽ xóa đơn thực giao (-TT), hủy phiếu trả kho chờ nhận và đưa DO về Đang giao để nhập lại số lượng.`
                        )
                      ) {
                        return;
                      }
                      setBusy(true);
                      setError("");
                      try {
                        const res = await apiFetch(
                          `${API_URL}/sync/vinamilk-orders/${encodeURIComponent(ordNum)}/revert-partial-delivery`,
                          { method: "POST" }
                        );
                        const data = (await res.json().catch(() => ({}))) as {
                          message?: string;
                          detail?: string;
                        };
                        if (!res.ok) {
                          throw new Error(data.detail || "Không thể hoàn tác chốt giao 1 phần.");
                        }
                        onUpdated(data.message || `Đã hoàn tác chốt giao 1 phần đơn ${ordNum}.`);
                        onClose();
                      } catch (e) {
                        setError(e instanceof Error ? e.message : "Lỗi hoàn tác chốt giao 1 phần.");
                      } finally {
                        setBusy(false);
                      }
                    }}
                    className="inline-flex items-center gap-1 rounded border border-rose-300 bg-rose-50 px-2.5 py-1 text-xs font-semibold text-rose-700 hover:bg-rose-100 disabled:opacity-50 dark:border-rose-500/40 dark:bg-rose-950/50 dark:text-rose-200 dark:hover:bg-rose-900/60"
                    title="Hoàn tác chốt giao 1 phần để nhập lại số lượng mới (chỉ dùng khi Thủ kho chưa nhận hàng hoàn)"
                  >
                    Hoàn tác chốt giao 1 phần
                  </button>
                </>
              )}
            {record.is_master && ["DRAFT", "ASSIGNED", "IN_TRANSIT"].includes(record.status) && (
              <button
                type="button"
                disabled={busy}
                onClick={() => void handleUnmerge()}
                className="rounded border border-amber-300 bg-amber-50 px-2.5 py-1 text-xs font-semibold text-amber-800 hover:bg-amber-100"
              >
                Hủy gộp DO Tổng (Tách lại DO lẻ)
              </button>
            )}
            {record.status === "DRAFT" && (record.variance_type || "NORMAL") === "NORMAL" && (
              offsetMode ? (
                <div className="flex flex-wrap items-center gap-1.5">
                  <select
                    value={selectedAdvanceId}
                    onChange={(e) => setSelectedAdvanceId(e.target.value)}
                    className="rounded border border-sky-300 bg-white px-2 py-1 text-xs text-slate-800"
                  >
                    <option value="">-- Chọn lệnh Dương kho cần bù --</option>
                    {advanceDOs.map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.code} ({a.sales_employee_name || a.employee_name || "NVBH"} · SL {a.total_qty})
                      </option>
                    ))}
                  </select>
                  <button
                    type="button"
                    disabled={busy || !selectedAdvanceId}
                    onClick={() => void handleOffsetPositive()}
                    className="rounded bg-sky-600 px-2.5 py-1 text-xs font-semibold text-white hover:bg-sky-700 disabled:bg-slate-300"
                  >
                    Xác nhận Bù DK
                  </button>
                  <button
                    type="button"
                    onClick={() => setOffsetMode(false)}
                    className="rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-600 hover:bg-slate-50"
                  >
                    Hủy
                  </button>
                </div>
              ) : (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => setOffsetMode(true)}
                  className="rounded border border-sky-300 bg-sky-50 px-2.5 py-1 text-xs font-semibold text-sky-800 hover:bg-sky-100"
                >
                  Bù Dương kho
                </button>
              )
            )}
            {record.status === "OFFSET" && record.variance_type === "POSITIVE_OFFSET" && (
              <button
                type="button"
                disabled={busy}
                onClick={() => void handleRevertOffset()}
                className="rounded border border-amber-400 bg-amber-50 px-2.5 py-1 text-xs font-semibold text-amber-800 hover:bg-amber-100 disabled:bg-slate-200"
              >
                Hủy Bù Dương kho (Hoàn tác)
              </button>
            )}
            {record.variance_type === "NEGATIVE_HOLD" && record.status === "DRAFT" && (
              <button
                type="button"
                disabled={busy}
                onClick={() => void handleReleaseNegativeHold()}
                className="inline-flex items-center gap-1 rounded bg-emerald-600 px-2.5 py-1.5 text-xs font-semibold text-white hover:bg-emerald-700 disabled:bg-slate-300"
              >
                <CheckCircle2 size={13} />
                Mở giao Âm kho (Sẵn sàng xuất)
              </button>
            )}
            {record.approval_status === "PENDING_APPROVAL" && record.status === "DRAFT" && (
              <>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handleApproveVariance(true)}
                  className="inline-flex items-center gap-1 rounded bg-sky-600 px-2.5 py-1.5 text-xs font-semibold text-white hover:bg-sky-700 disabled:bg-slate-300"
                >
                  <CheckCircle2 size={13} />
                  Duyệt Xuất Dương kho
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handleApproveVariance(false)}
                  className="rounded border border-rose-300 bg-rose-50 px-2.5 py-1 text-xs font-semibold text-rose-700 hover:bg-rose-100 disabled:bg-slate-200"
                >
                  Từ chối
                </button>
              </>
            )}
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded bg-red-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-red-800"
          >
            Đóng
          </button>
        </div>
      </div>

      <PartialDeliverySettleModal
        isOpen={Boolean(partialSettleOrderNum)}
        onClose={() => setPartialSettleOrderNum(null)}
        orderNumber={partialSettleOrderNum ?? ""}
        onSuccess={(msg) => {
          setPartialSettleOrderNum(null);
          onUpdated(msg);
          onClose();
        }}
      />
    </div>
  );
}

"use client";

import { useMemo } from "react";
import { Printer, X } from "lucide-react";
import { formatCartonBox, formatNumber, formatVNDFull } from "@/lib/format";
import type { DeliveryOrderRecord } from "./DeliveryOrderDetailModal";

interface BatchDOPrintModalProps {
  deliveryOrders: DeliveryOrderRecord[];
  bankBin?: string;
  bankAccount?: string;
  bankAccountName?: string;
  onClose: () => void;
}

interface DeliveryOrderGroup {
  key: string;
  label: string;
  deliveryOrders: DeliveryOrderRecord[];
}

function escapeHtml(value: unknown): string {
  return String(value ?? "").replace(/[&<>"']/g, (character) => {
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

function getCustomerGroupKey(order: DeliveryOrderRecord): string {
  if (order.store_id != null) return `STORE:${order.store_id}`;
  const customerCode = (order.customer_code || "").trim().toUpperCase();
  return customerCode ? `CUSTOMER:${customerCode}` : `DO:${order.id}`;
}

function getCustomerLabel(order: DeliveryOrderRecord): string {
  const name = order.store_name || order.customer_name || order.customer_code || "Chưa xác định khách hàng";
  return order.customer_code ? `${name} (${order.customer_code})` : name;
}

function formatPrintDate(value: string | null | undefined): string {
  if (!value) return "—";
  const parts = value.slice(0, 10).split("-");
  return parts.length === 3 ? `${parts[2]}/${parts[1]}/${parts[0]}` : value;
}

export default function BatchDOPrintModal({
  deliveryOrders,
  bankBin = "970436",
  bankAccount = "",
  bankAccountName = "",
  onClose,
}: BatchDOPrintModalProps) {
  const customerGroups = useMemo(() => {
    const groups = new Map<string, DeliveryOrderGroup>();
    for (const order of deliveryOrders) {
      const key = getCustomerGroupKey(order);
      const group = groups.get(key);
      if (group) {
        group.deliveryOrders.push(order);
      } else {
        groups.set(key, {
          key,
          label: getCustomerLabel(order),
          deliveryOrders: [order],
        });
      }
    }
    return Array.from(groups.values())
      .map((group) => ({
        ...group,
        deliveryOrders: [...group.deliveryOrders].sort(
          (a, b) =>
            (a.planned_date || "").localeCompare(b.planned_date || "") ||
            a.code.localeCompare(b.code, "vi"),
        ),
      }))
      .sort((a, b) => a.label.localeCompare(b.label, "vi"));
  }, [deliveryOrders]);

  function handlePrintAll() {
    const pagesHtml = customerGroups
      .flatMap((group) =>
        group.deliveryOrders.map((d, orderIndex) => {
        const rowsHtml = (d.items || [])
          .map((it, idx) => {
            const bpc = Number(it.effective_boxes_per_carton ?? it.boxes_per_carton ?? 1);
            const qty = Number(it.quantity || 0);
            const cartonLabel = `${bpc <= 1 ? "⚠ Chưa ĐK quy cách · " : ""}${formatCartonBox(qty, bpc, it.unit_name || undefined)}`;
            return `
          <tr>
            <td style="text-align:center">${idx + 1}</td>
            <td class="sku">${escapeHtml(it.invoice_product_code || it.sku || "—")}</td>
            <td>${escapeHtml(it.invoice_product_name || it.product_name || "—")}
              <div class="source">Đơn nguồn: ${escapeHtml(it.source_order_number || "—")}</div>
            </td>
            <td style="text-align:center">${escapeHtml(it.unit_name || "đơn vị")}</td>
            <td style="text-align:center">${formatNumber(Number(it.sale_qty || 0))}</td>
            <td style="text-align:center">${formatNumber(Number(it.promo_qty || 0))}</td>
            <td>${escapeHtml(cartonLabel)}</td>
            <td style="text-align:center;font-weight:700">${formatNumber(qty)}</td>
            <td style="text-align:right">${Number(it.unit_price || 0).toLocaleString("vi-VN")}</td>
            <td style="text-align:right;color:#b91c1c">${Number(it.discount_amount || 0).toLocaleString("vi-VN")}</td>
            <td style="text-align:right;font-weight:700">${Number(it.amount || 0).toLocaleString("vi-VN")}</td>
          </tr>`;
          })
          .join("") || '<tr><td colspan="11" style="text-align:center">Không có chi tiết sản phẩm</td></tr>';

        const amountInt = Math.max(0, Math.round(Number(d.total_amount || 0)));
        const discountTotal = (d.items || []).reduce(
          (total, item) => total + Number(item.discount_amount || 0),
          0,
        );
        const sourceOrders = [...new Set((d.sources || []).map((source) => source.order_number).filter(Boolean))];
        const transferContent = encodeURIComponent(`TT ${d.code}`);
        const qrBlock = bankAccount
          ? `<div style="text-align:center">
               <img src="https://img.vietqr.io/image/${encodeURIComponent(bankBin)}-${encodeURIComponent(bankAccount)}-compact2.png?amount=${amountInt}&addInfo=${transferContent}&accountName=${encodeURIComponent(bankAccountName)}" width="110" height="110" alt="VietQR" />
               <div style="font-size:9px;margin-top:2px">Quét VietQR · ND: TT ${escapeHtml(d.code)}</div>
             </div>`
          : "";

        return `
        <div class="do-page">
          <div style="display:flex;justify-content:space-between;align-items:flex-start;border-bottom:2px solid #14263d;padding-bottom:8px;margin-bottom:10px">
            <div>
              <div class="group-label">CỬA HÀNG / KHÁCH HÀNG: ${escapeHtml(group.label)} · PHIẾU ${orderIndex + 1}/${group.deliveryOrders.length}</div>
              <h2 style="margin:4px 0;font-size:15px;color:#14263d">PHIẾU GIAO HÀNG CHI TIẾT</h2>
              <div style="font-size:11px;margin-top:4px">
                <strong>Mã DO:</strong> ${escapeHtml(d.code)} · <strong>Ngày giao:</strong> ${formatPrintDate(d.planned_date)}<br/>
                <strong>Địa chỉ:</strong> ${escapeHtml(d.customer_address || "—")} · <strong>SĐT:</strong> ${escapeHtml(d.store_phone || "—")}<br/>
                <strong>Tuyến:</strong> ${escapeHtml(d.store_route || "—")} · <strong>NVGH:</strong> ${escapeHtml(d.employee_name || d.employee_code || "Chưa phân công")}<br/>
                <strong>Đơn hàng nguồn (${sourceOrders.length}):</strong> ${escapeHtml(sourceOrders.join(", ") || "—")}
              </div>
            </div>
            ${qrBlock}
          </div>
          <table style="width:100%;border-collapse:collapse;font-size:11px">
            <thead>
              <tr style="background:#f1f5f9">
                <th style="border:1px solid #cbd5e1;padding:4px">STT</th>
                <th style="border:1px solid #cbd5e1;padding:4px">Mã SP</th>
                <th style="border:1px solid #cbd5e1;padding:4px">Tên sản phẩm / Đơn nguồn</th>
                <th style="border:1px solid #cbd5e1;padding:4px">ĐVT</th>
                <th style="border:1px solid #cbd5e1;padding:4px">SL bán</th>
                <th style="border:1px solid #cbd5e1;padding:4px">SL KM</th>
                <th style="border:1px solid #cbd5e1;padding:4px">Thùng / Lẻ</th>
                <th style="border:1px solid #cbd5e1;padding:4px">Tổng SL</th>
                <th style="border:1px solid #cbd5e1;padding:4px;text-align:right">Đơn giá</th>
                <th style="border:1px solid #cbd5e1;padding:4px;text-align:right">Chiết khấu</th>
                <th style="border:1px solid #cbd5e1;padding:4px;text-align:right">Thành tiền</th>
              </tr>
            </thead>
            <tbody>${rowsHtml}</tbody>
            <tfoot>
              <tr style="font-weight:bold;background:#f8fafc">
                <td colspan="7" style="border:1px solid #cbd5e1;padding:5px;text-align:right">TỔNG CỘNG</td>
                <td style="border:1px solid #cbd5e1;padding:5px;text-align:center">${formatNumber(d.total_qty)}</td>
                <td style="border:1px solid #cbd5e1;padding:5px;text-align:right">—</td>
                <td style="border:1px solid #cbd5e1;padding:5px;text-align:right">${discountTotal.toLocaleString("vi-VN")}</td>
                <td style="border:1px solid #cbd5e1;padding:5px;text-align:right">${amountInt.toLocaleString("vi-VN")} đ</td>
              </tr>
            </tfoot>
          </table>
          <div style="display:flex;justify-content:space-between;margin-top:24px;font-size:11px;text-align:center">
            <div style="width:30%"><strong>Người giao hàng kiểm đếm</strong><br/><br/><br/>(${escapeHtml(d.employee_name || "Ký, ghi rõ họ tên")})</div>
            <div style="width:30%"><strong>Khách hàng kiểm nhận</strong><br/><br/><br/>(Ký, ghi rõ họ tên)</div>
            <div style="width:30%"><strong>Ghi chú giao hàng</strong><br/><br/><br/>&nbsp;</div>
          </div>
        </div>`;
        }),
      )
      .join("");

    const win = window.open("", "_blank", "width=900,height=700");
    if (!win) {
      window.alert("Trình duyệt đã chặn cửa sổ in. Vui lòng cho phép popup rồi thử lại.");
      return;
    }
    win.document.write(`
      <!doctype html><html><head><meta charset="utf-8">
          <title>In chi tiết ${deliveryOrders.length} DO theo cửa hàng</title>
          <style>
            body { font-family: Arial, sans-serif; margin: 0; color: #1e293b; }
            .do-page { break-after: page; page-break-after: always; padding: 8px; }
            .do-page:last-child { page-break-after: auto; }
            td, th { border: 1px solid #cbd5e1; padding: 4px 5px; }
            th { white-space: nowrap; }
            .sku { font-family: monospace; font-weight: 700; white-space: nowrap; }
            .source { margin-top: 2px; color: #64748b; font-size: 9px; }
            .group-label { color: #0369a1; font-size: 11px; font-weight: 700; }
            @page { size: A4 landscape; margin: 10mm; }
          </style>
        </head><body>${pagesHtml}</body>
      </html>
    `);
    win.document.close();
    win.focus();
    setTimeout(() => win.print(), 350);
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-3">
      <div className="flex max-h-[85vh] w-full max-w-2xl flex-col border border-slate-400 bg-white shadow-lg">
        <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
          <div className="flex items-center gap-2">
            <Printer size={17} className="text-red-500" />
            <h2 className="text-xs font-bold uppercase tracking-wide text-white">
              In chi tiết {deliveryOrders.length} DO · {customerGroups.length} cửa hàng / khách hàng
            </h2>
          </div>
          <button type="button" onClick={onClose} className="rounded p-1 text-white hover:bg-white/10">
            <X size={16} />
          </button>
        </div>

        <div className="flex-1 overflow-y-auto px-3 py-2.5">
          <div className="overflow-x-auto">
            <table className="w-full border-collapse text-left">
              <thead>
                <tr className="bg-slate-100 text-[10px] font-semibold text-slate-600">
                  <th className="px-2 py-1.5">Cửa hàng / Khách hàng</th>
                  <th className="px-2 py-1.5">Mã DO</th>
                  <th className="px-2 py-1.5 text-center">Tổng SL</th>
                  <th className="px-2 py-1.5 text-right">Tổng tiền</th>
                </tr>
              </thead>
              <tbody>
                {customerGroups.flatMap((group) => [
                  <tr key={`group:${group.key}`} className="border-b border-sky-100 bg-sky-50 text-[10px] font-bold text-sky-800">
                    <td colSpan={4} className="px-2 py-1.5">{group.label} · {group.deliveryOrders.length} DO</td>
                  </tr>,
                  ...group.deliveryOrders.map((d) => (
                    <tr key={d.id} className="border-b border-slate-100 even:bg-amber-50/40 text-[11px]">
                      <td className="px-2 py-1.5 pl-5 text-slate-600">{d.customer_address || "Chưa có địa chỉ"}</td>
                      <td className="px-2 py-1.5 font-mono font-semibold text-sky-700">{d.code}</td>
                      <td className="px-2 py-1.5 text-center font-semibold">{formatNumber(d.total_qty)}</td>
                      <td className="px-2 py-1.5 text-right font-medium text-slate-700">{formatVNDFull(d.total_amount)}</td>
                    </tr>
                  )),
                ])}
              </tbody>
            </table>
          </div>
        </div>

        <div className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
          <span className="text-[10px] text-slate-500">Mỗi DO in thành một trang; các DO cùng cửa hàng được xếp liền nhau.</span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              className="rounded bg-red-700 hover:bg-red-800 px-3 py-1.5 text-xs font-semibold text-white transition-colors"
            >
              Đóng
            </button>
            <button
              type="button"
              onClick={handlePrintAll}
              className="inline-flex items-center gap-1.5 rounded bg-sky-600 hover:bg-sky-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors"
            >
              <Printer size={13} />
              In ngay ({deliveryOrders.length} phiếu)
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

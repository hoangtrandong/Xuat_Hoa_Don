"use client";

import { Printer, QrCode, X } from "lucide-react";
import { formatNumber, formatVNDFull } from "@/lib/format";
import type { DeliveryOrderRecord } from "./DeliveryOrderDetailModal";

interface BatchDOPrintModalProps {
  deliveryOrders: DeliveryOrderRecord[];
  bankBin?: string;
  bankAccount?: string;
  bankAccountName?: string;
  onClose: () => void;
}

export default function BatchDOPrintModal({
  deliveryOrders,
  bankBin = "970436",
  bankAccount = "",
  bankAccountName = "",
  onClose,
}: BatchDOPrintModalProps) {
  function handlePrintAll() {
    const pagesHtml = deliveryOrders
      .map((d) => {
        const rowsHtml = (d.items || [])
          .map((it, idx) => {
            const bpc = Math.max(1, Number(it.boxes_per_carton || 1));
            const cartons = Math.floor(Number(it.quantity || 0) / bpc);
            const loose = Number(it.quantity || 0) % bpc;
            return `
          <tr>
            <td style="text-align:center">${idx + 1}</td>
            <td>${it.sku}</td>
            <td>${it.product_name}</td>
            <td style="text-align:center">${cartons}T ${loose}H</td>
            <td style="text-align:center">${it.quantity}</td>
            <td style="text-align:right">${Number(it.amount || 0).toLocaleString("vi-VN")}</td>
          </tr>`;
          })
          .join("");

        const amountInt = Math.max(0, Math.round(Number(d.total_amount || 0)));
        const transferContent = encodeURIComponent(`TT ${d.code}`);
        const qrBlock = bankAccount
          ? `<div style="text-align:center">
               <img src="https://img.vietqr.io/image/${encodeURIComponent(bankBin)}-${encodeURIComponent(bankAccount)}-compact2.png?amount=${amountInt}&addInfo=${transferContent}&accountName=${encodeURIComponent(bankAccountName)}" width="110" height="110" alt="VietQR" />
               <div style="font-size:9px;margin-top:2px">Quét VietQR · ND: TT ${d.code}</div>
             </div>`
          : "";

        return `
        <div class="do-page">
          <div style="display:flex;justify-content:space-between;align-items:flex-start;border-bottom:2px solid #14263d;padding-bottom:8px;margin-bottom:10px">
            <div>
              <h2 style="margin:0;font-size:15px;color:#14263d">PHIẾU GIAO HÀNG (DELIVERY ORDER)</h2>
              <div style="font-size:11px;margin-top:4px">
                <strong>Mã DO:</strong> ${d.code} · <strong>Ngày:</strong> ${d.planned_date || "—"}<br/>
                <strong>Khách hàng:</strong> ${d.customer_code || ""} - ${d.customer_name || "—"}<br/>
                <strong>Địa chỉ:</strong> ${d.customer_address || "—"} · <strong>Tuyến:</strong> ${d.store_route || "—"}<br/>
                <strong>NVGH:</strong> ${d.employee_name || d.employee_code || "—"}
              </div>
            </div>
            ${qrBlock}
          </div>
          <table style="width:100%;border-collapse:collapse;font-size:11px">
            <thead>
              <tr style="background:#f1f5f9">
                <th style="border:1px solid #cbd5e1;padding:4px">STT</th>
                <th style="border:1px solid #cbd5e1;padding:4px">Mã SP</th>
                <th style="border:1px solid #cbd5e1;padding:4px">Tên sản phẩm</th>
                <th style="border:1px solid #cbd5e1;padding:4px">Thùng/Hộp</th>
                <th style="border:1px solid #cbd5e1;padding:4px">Tổng SL</th>
                <th style="border:1px solid #cbd5e1;padding:4px;text-align:right">Thành tiền</th>
              </tr>
            </thead>
            <tbody>${rowsHtml}</tbody>
            <tfoot>
              <tr style="font-weight:bold;background:#f8fafc">
                <td colspan="4" style="border:1px solid #cbd5e1;padding:5px;text-align:right">TỔNG CỘNG</td>
                <td style="border:1px solid #cbd5e1;padding:5px;text-align:center">${d.total_qty}</td>
                <td style="border:1px solid #cbd5e1;padding:5px;text-align:right">${amountInt.toLocaleString("vi-VN")} đ</td>
              </tr>
            </tfoot>
          </table>
          <div style="display:flex;justify-content:space-between;margin-top:24px;font-size:11px;text-align:center">
            <div style="width:30%"><strong>Người lập phiếu</strong><br/><br/><br/>(Ký, ghi rõ họ tên)</div>
            <div style="width:30%"><strong>NV Giao hàng</strong><br/><br/><br/>(Ký, ghi rõ họ tên)</div>
            <div style="width:30%"><strong>Khách hàng ký nhận (POD)</strong><br/><br/><br/>(Ký, ghi rõ họ tên)</div>
          </div>
        </div>`;
      })
      .join("");

    const win = window.open("", "_blank", "width=900,height=700");
    if (!win) return;
    win.document.write(`
      <html>
        <head>
          <title>In hàng loạt ${deliveryOrders.length} Lệnh Giao Hàng</title>
          <style>
            body { font-family: Arial, sans-serif; margin: 16px; color: #1e293b; }
            .do-page { page-break-after: always; padding-bottom: 16px; }
            .do-page:last-child { page-break-after: auto; }
            td, th { border: 1px solid #cbd5e1; padding: 4px 6px; }
          </style>
        </head>
        <body>${pagesHtml}</body>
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
            <QrCode size={17} className="text-red-500" />
            <h2 className="text-xs font-bold uppercase tracking-wide text-white">
              In hàng loạt {deliveryOrders.length} Lệnh Giao Hàng (kèm VietQR)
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
                  <th className="px-2 py-1.5">Mã DO</th>
                  <th className="px-2 py-1.5">Khách hàng</th>
                  <th className="px-2 py-1.5 text-center">Tổng SL</th>
                  <th className="px-2 py-1.5 text-right">Tổng tiền</th>
                </tr>
              </thead>
              <tbody>
                {deliveryOrders.map((d) => (
                  <tr key={d.id} className="border-b border-slate-100 even:bg-amber-50/40 text-[11px]">
                    <td className="px-2 py-1.5 font-mono font-semibold text-sky-700">{d.code}</td>
                    <td className="px-2 py-1.5 text-slate-700">{d.customer_name || d.customer_code}</td>
                    <td className="px-2 py-1.5 text-center font-semibold">{formatNumber(d.total_qty)}</td>
                    <td className="px-2 py-1.5 text-right font-medium text-slate-700">{formatVNDFull(d.total_amount)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        <div className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
          <span className="text-[10px] text-slate-500">Mỗi Lệnh Giao Hàng sẽ tự động ngắt trang khi in.</span>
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

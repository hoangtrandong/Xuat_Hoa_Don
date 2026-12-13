"use client";

import Badge from "@/components/ui/Badge";
import { formatDateTime, formatVNDFull } from "@/lib/format";

export interface CashReceiptItem {
  id: number;
  code: string;
  party_type: "EMPLOYEE" | "STORE" | string;
  party_id: number;
  party_code: string | null;
  party_name: string | null;
  settlement_date: string | null;
  amount: number;
  receipt_date: string;
  note: string | null;
  created_by: string | null;
  created_at: string;
}

interface CashReceiptsTabProps {
  items: CashReceiptItem[];
  page: number;
  totalPages: number;
  total: number;
  onPageChange: (nextPage: number) => void;
}

export default function CashReceiptsTab({
  items,
  page,
  totalPages,
  total,
  onPageChange,
}: CashReceiptsTabProps) {
  return (
    <div>
      <table className="w-full border-collapse text-left">
        <thead>
          <tr className="border-b border-slate-200 bg-slate-100 text-[10px] font-semibold uppercase text-slate-600">
            <th className="px-3 py-2">Mã phiếu thu</th>
            <th className="px-3 py-2">Loại đối tượng</th>
            <th className="px-3 py-2">Đối tượng nộp tiền</th>
            <th className="px-3 py-2 text-right">Số tiền thu</th>
            <th className="px-3 py-2">Ghi chú</th>
            <th className="px-3 py-2">Người lập</th>
            <th className="px-3 py-2">Thời gian</th>
          </tr>
        </thead>
        <tbody>
          {items.length === 0 ? (
            <tr>
              <td colSpan={7} className="px-4 py-8 text-center text-xs text-slate-500">
                Chưa có phiếu thu tiền mặt nào.
              </td>
            </tr>
          ) : (
            items.map((r) => (
              <tr
                key={r.id}
                className="border-b border-slate-100 text-[11px] even:bg-amber-50/40 hover:bg-sky-50/50"
              >
                <td className="px-3 py-2 font-mono font-bold text-slate-800">{r.code}</td>
                <td className="px-3 py-2">
                  {r.party_type === "EMPLOYEE" ? (
                    <Badge variant="info">Nhân viên</Badge>
                  ) : (
                    <Badge variant="success">Cửa hàng</Badge>
                  )}
                </td>
                <td className="px-3 py-2 font-medium text-slate-800">
                  {r.party_code ? `${r.party_code} · ` : ""}
                  {r.party_name || `#${r.party_id}`}
                </td>
                <td className="px-3 py-2 text-right font-bold text-emerald-700">
                  {formatVNDFull(r.amount)}
                </td>
                <td className="px-3 py-2 text-slate-600">{r.note || "—"}</td>
                <td className="px-3 py-2 text-[10px] text-slate-500">{r.created_by || "—"}</td>
                <td className="px-3 py-2 text-[10px] text-slate-500">
                  {formatDateTime(r.receipt_date || r.created_at)}
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>

      <div className="flex items-center justify-between border-t border-slate-200 bg-slate-50 px-3 py-2 text-[11px] text-slate-600">
        <span>
          Tổng: <strong>{total}</strong> phiếu thu tiền mặt · Trang{" "}
          <strong>
            {page}/{totalPages}
          </strong>
        </span>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            disabled={page <= 1}
            onClick={() => onPageChange(page - 1)}
            className="rounded border border-slate-300 bg-white px-2.5 py-1 text-xs font-semibold text-slate-700 hover:bg-slate-100 disabled:cursor-not-allowed disabled:opacity-40"
          >
            Trang trước
          </button>
          <button
            type="button"
            disabled={page >= totalPages}
            onClick={() => onPageChange(page + 1)}
            className="rounded border border-slate-300 bg-white px-2.5 py-1 text-xs font-semibold text-slate-700 hover:bg-slate-100 disabled:cursor-not-allowed disabled:opacity-40"
          >
            Trang sau
          </button>
        </div>
      </div>
    </div>
  );
}

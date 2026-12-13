"use client";

import Badge from "@/components/ui/Badge";
import { formatDateTime, formatVNDFull } from "@/lib/format";

export interface BankReceiptItem {
  id: number;
  code: string;
  bank_name: string | null;
  account_number: string | null;
  ref_number: string | null;
  transaction_date: string;
  store_id: number | null;
  store_code: string | null;
  store_name: string | null;
  amount: number;
  allocated_amount: number;
  unallocated_amount: number;
  status: string;
  description: string | null;
  created_by: string | null;
  created_at: string;
}

interface BankReceiptsTabProps {
  items: BankReceiptItem[];
  page: number;
  totalPages: number;
  total: number;
  onPageChange: (nextPage: number) => void;
}

export default function BankReceiptsTab({
  items,
  page,
  totalPages,
  total,
  onPageChange,
}: BankReceiptsTabProps) {
  return (
    <div>
      <table className="w-full border-collapse text-left">
        <thead>
          <tr className="border-b border-slate-200 bg-slate-100 text-[10px] font-semibold uppercase text-slate-600">
            <th className="px-3 py-2">Mã phiếu / Mã GD</th>
            <th className="px-3 py-2">Ngân hàng / Số TK</th>
            <th className="px-3 py-2">Cửa hàng</th>
            <th className="px-3 py-2 text-right">Số tiền</th>
            <th className="px-3 py-2 text-right">Chờ phân bổ</th>
            <th className="px-3 py-2 text-center">Trạng thái</th>
            <th className="px-3 py-2">Nội dung sao kê</th>
            <th className="px-3 py-2">Ngày GD</th>
          </tr>
        </thead>
        <tbody>
          {items.length === 0 ? (
            <tr>
              <td colSpan={8} className="px-4 py-8 text-center text-xs text-slate-500">
                Chưa có phiếu thu chuyển khoản nào. Nhấn &ldquo;Up sao kê ngân hàng&rdquo; để nhập
                từ file Excel/CSV.
              </td>
            </tr>
          ) : (
            items.map((b) => (
              <tr
                key={b.id}
                className="border-b border-slate-100 text-[11px] even:bg-amber-50/40 hover:bg-sky-50/50"
              >
                <td className="px-3 py-2">
                  <div className="font-mono font-bold text-slate-800">{b.code}</div>
                  {b.ref_number && (
                    <div className="font-mono text-[10px] text-slate-500">{b.ref_number}</div>
                  )}
                </td>
                <td className="px-3 py-2 text-slate-700">
                  <div className="font-medium">{b.bank_name || "—"}</div>
                  <div className="text-[10px] text-slate-500">{b.account_number || "—"}</div>
                </td>
                <td className="px-3 py-2 font-medium text-slate-800">
                  {b.store_name ? (
                    <span>
                      {b.store_code ? `${b.store_code} · ` : ""}
                      {b.store_name}
                    </span>
                  ) : (
                    <span className="text-slate-400">Chưa gán</span>
                  )}
                </td>
                <td className="px-3 py-2 text-right font-bold text-emerald-700">
                  {formatVNDFull(b.amount)}
                </td>
                <td className="px-3 py-2 text-right font-semibold text-amber-700">
                  {formatVNDFull(b.unallocated_amount)}
                </td>
                <td className="px-3 py-2 text-center">
                  {b.status === "UNALLOCATED" ? (
                    <Badge variant="warning">Chờ phân bổ</Badge>
                  ) : b.status === "PARTIAL" || b.status === "PARTIALLY_ALLOCATED" ? (
                    <Badge variant="info">Phân bổ 1 phần</Badge>
                  ) : (
                    <Badge variant="success">Đã phân bổ</Badge>
                  )}
                </td>
                <td className="max-w-xs px-3 py-2 text-slate-600">
                  <div className="line-clamp-2">{b.description || "—"}</div>
                </td>
                <td className="whitespace-nowrap px-3 py-2 text-[10px] text-slate-500">
                  {formatDateTime(b.transaction_date || b.created_at)}
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>

      <div className="flex items-center justify-between border-t border-slate-200 bg-slate-50 px-3 py-2 text-[11px] text-slate-600">
        <span>
          Tổng: <strong>{total}</strong> phiếu chuyển khoản · Trang{" "}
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

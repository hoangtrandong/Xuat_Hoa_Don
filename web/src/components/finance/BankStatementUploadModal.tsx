"use client";

import { useMemo, useRef, useState } from "react";
import {
  AlertCircle,
  CheckCircle2,
  FileSpreadsheet,
  Landmark,
  Loader2,
  Upload,
  X,
} from "lucide-react";
import { API_URL, apiFetch } from "@/lib/api";
import { formatVNDFull } from "@/lib/format";

export interface StoreOption {
  store_id: number;
  code: string;
  name: string;
  phone?: string | null;
}

interface PreviewRow {
  row_index: number;
  transaction_date: string | null;
  raw_date: string;
  ref_number: string;
  amount: number;
  balance: number | null;
  description: string;
  status: "READY" | "DUPLICATE" | "INVALID" | string;
  error: string | null;
  suggested_store_id: number | null;
  suggested_store_code: string | null;
  suggested_store_name: string | null;
  match_reason: string | null;
}

interface PreviewResponse {
  bank_name: string;
  account_number: string | null;
  account_holder: string | null;
  period_text: string | null;
  total_rows: number;
  ready_count: number;
  duplicate_count: number;
  invalid_count: number;
  skipped_debit_count: number;
  total_ready_amount: number;
  rows: PreviewRow[];
}

interface CommitResponse {
  created_count: number;
  skipped_duplicate_count: number;
  failed_count: number;
  errors: string[];
}

interface BankStatementUploadModalProps {
  stores: StoreOption[];
  onClose: () => void;
  onSuccess: (message: string) => void;
}

const inputCls =
  "w-full min-w-0 rounded border border-slate-300 bg-white px-2 py-1 text-xs text-slate-800 focus:border-sky-500 focus:outline-none focus:ring-1 focus:ring-sky-500 disabled:bg-slate-100";

export default function BankStatementUploadModal({
  stores,
  onClose,
  onSuccess,
}: BankStatementUploadModalProps) {
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const [bankName, setBankName] = useState("VietinBank");
  const [accountNumber, setAccountNumber] = useState("");
  const [selectedFile, setSelectedFile] = useState<File | null>(null);

  const [parsing, setParsing] = useState(false);
  const [committing, setCommitting] = useState(false);
  const [error, setError] = useState("");
  const [preview, setPreview] = useState<PreviewResponse | null>(null);

  const [selectedRowIndices, setSelectedRowIndices] = useState<Record<number, boolean>>({});
  const [rowStoreMap, setRowStoreMap] = useState<Record<number, string>>({});
  const [statusFilter, setStatusFilter] = useState<"ALL" | "READY" | "DUPLICATE" | "INVALID">("ALL");

  const handleFileChange = async (file: File | null) => {
    setError("");
    setPreview(null);
    setSelectedFile(file);
    if (!file) return;

    setParsing(true);
    try {
      const formData = new FormData();
      formData.append("file", file);
      if (bankName.trim()) formData.append("bank_name", bankName.trim());
      if (accountNumber.trim()) formData.append("account_number", accountNumber.trim());

      const res = await apiFetch(`${API_URL}/bank-receipts/import/preview`, {
        method: "POST",
        body: formData,
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || "Không thể đọc file sao kê ngân hàng.");
      }
      const parsed = data as PreviewResponse;
      setPreview(parsed);
      if (parsed.bank_name) setBankName(parsed.bank_name);
      if (parsed.account_number && !accountNumber.trim()) {
        setAccountNumber(parsed.account_number);
      }

      const nextSelected: Record<number, boolean> = {};
      const nextStores: Record<number, string> = {};
      for (const r of parsed.rows) {
        nextSelected[r.row_index] = r.status === "READY";
        if (r.suggested_store_id) {
          nextStores[r.row_index] = String(r.suggested_store_id);
        }
      }
      setSelectedRowIndices(nextSelected);
      setRowStoreMap(nextStores);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi đọc file sao kê.");
    } finally {
      setParsing(false);
    }
  };

  const filteredRows = useMemo(() => {
    if (!preview) return [];
    if (statusFilter === "ALL") return preview.rows;
    return preview.rows.filter((r) => r.status === statusFilter);
  }, [preview, statusFilter]);

  const selectedReadyRows = useMemo(() => {
    if (!preview) return [];
    return preview.rows.filter(
      (r) => r.status === "READY" && selectedRowIndices[r.row_index] && r.transaction_date
    );
  }, [preview, selectedRowIndices]);

  const selectedTotalAmount = useMemo(
    () => selectedReadyRows.reduce((sum, r) => sum + r.amount, 0),
    [selectedReadyRows]
  );

  const toggleAllReady = (checked: boolean) => {
    if (!preview) return;
    const next = { ...selectedRowIndices };
    for (const r of preview.rows) {
      if (r.status === "READY") {
        next[r.row_index] = checked;
      }
    }
    setSelectedRowIndices(next);
  };

  const handleCommit = async () => {
    if (!preview || selectedReadyRows.length === 0) return;
    setCommitting(true);
    setError("");
    try {
      const payload = {
        bank_name: bankName.trim() || preview.bank_name || "VietinBank",
        account_number: accountNumber.trim() || preview.account_number || null,
        rows: selectedReadyRows.map((r) => ({
          transaction_date: r.transaction_date,
          ref_number: r.ref_number,
          amount: r.amount,
          description: r.description,
          store_id: rowStoreMap[r.row_index] ? Number(rowStoreMap[r.row_index]) : null,
        })),
      };

      const res = await apiFetch(`${API_URL}/bank-receipts/import/commit`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok) {
        throw new Error(data.detail || "Lỗi khi lưu phiếu thu chuyển khoản.");
      }
      const result = data as CommitResponse;
      if (result.errors && result.errors.length > 0 && result.created_count === 0) {
        setError(result.errors.join("; "));
        return;
      }
      const msg =
        `Đã tạo ${result.created_count} phiếu thu chuyển khoản (Chờ phân bổ)` +
        (result.skipped_duplicate_count > 0
          ? `, bỏ qua ${result.skipped_duplicate_count} dòng trùng.`
          : ".");
      onSuccess(msg);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Lỗi lưu sao kê ngân hàng.");
    } finally {
      setCommitting(false);
    }
  };

  const allReadyChecked =
    !!preview &&
    preview.ready_count > 0 &&
    preview.rows.filter((r) => r.status === "READY").every((r) => selectedRowIndices[r.row_index]);

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/60 p-3">
      <div className="flex max-h-[92vh] w-full max-w-6xl flex-col border border-slate-400 bg-white shadow-lg">
        {/* Header chuẩn CreateOrderForm */}
        <div className="flex items-center justify-between bg-[#14263d] px-3 py-2 text-white">
          <div className="flex items-center gap-2">
            <Landmark size={17} className="text-red-500" />
            <h2 className="text-xs font-bold uppercase tracking-wide text-white">
              Up sao kê ngân hàng (Tạo phiếu thu chuyển khoản chờ phân bổ)
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded p-1 text-white hover:bg-white/10"
            aria-label="Đóng"
          >
            <X size={16} />
          </button>
        </div>

        {/* Thân Form */}
        <div className="flex-1 overflow-y-auto">
          {/* Bước 1: Thông tin ngân hàng & Chọn file */}
          <div className="border-b border-slate-200 px-3 py-2.5">
            <div className="grid gap-x-3 gap-y-2 sm:grid-cols-2 xl:grid-cols-4">
              <div>
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Ngân hàng
                </label>
                <select
                  value={bankName}
                  onChange={(e) => setBankName(e.target.value)}
                  className={inputCls}
                >
                  <option value="VietinBank">VietinBank (Form chuẩn TKNH)</option>
                  <option value="Vietcombank">Vietcombank</option>
                  <option value="Techcombank">Techcombank</option>
                  <option value="BIDV">BIDV</option>
                  <option value="MB Bank">MB Bank</option>
                  <option value="Khác">Ngân hàng khác</option>
                </select>
              </div>

              <div>
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  Số tài khoản nhận (tự động đọc từ file)
                </label>
                <input
                  type="text"
                  value={accountNumber}
                  onChange={(e) => setAccountNumber(e.target.value)}
                  placeholder="VD: 101871845954"
                  className={inputCls}
                />
              </div>

              <div className="sm:col-span-2">
                <label className="mb-0.5 block text-[10px] font-semibold text-slate-600">
                  File sao kê (.xlsx, .csv)
                </label>
                <div className="flex items-center gap-2">
                  <input
                    ref={fileInputRef}
                    type="file"
                    accept=".xlsx,.csv"
                    onChange={(e) => handleFileChange(e.target.files?.[0] || null)}
                    className="hidden"
                  />
                  <button
                    type="button"
                    onClick={() => fileInputRef.current?.click()}
                    disabled={parsing || committing}
                    className="inline-flex items-center gap-1.5 rounded border border-sky-600 bg-sky-50 px-2.5 py-1 text-xs font-semibold text-sky-700 hover:bg-sky-100 disabled:opacity-50"
                  >
                    {parsing ? (
                      <Loader2 size={13} className="animate-spin" />
                    ) : (
                      <Upload size={13} />
                    )}
                    {selectedFile ? "Chọn file khác" : "Chọn file sao kê"}
                  </button>
                  <span className="truncate text-xs text-slate-600">
                    {selectedFile ? (
                      <span className="inline-flex items-center gap-1 font-medium text-slate-800">
                        <FileSpreadsheet size={13} className="text-emerald-600" />
                        {selectedFile.name}
                      </span>
                    ) : (
                      "Chưa chọn file (hỗ trợ trực tiếp file xuất từ VietinBank)"
                    )}
                  </span>
                </div>
              </div>
            </div>

            {preview && (
              <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 rounded border border-sky-100 bg-sky-50/60 px-2.5 py-1.5 text-[11px] text-slate-700">
                <span>
                  <strong className="text-sky-900">Ngân hàng:</strong> {preview.bank_name}
                </span>
                {preview.account_number && (
                  <span>
                    <strong className="text-sky-900">Số TK:</strong> {preview.account_number}
                  </span>
                )}
                {preview.account_holder && (
                  <span>
                    <strong className="text-sky-900">Chủ TK:</strong> {preview.account_holder}
                  </span>
                )}
                {preview.period_text && (
                  <span>
                    <strong className="text-sky-900">Kỳ:</strong> {preview.period_text}
                  </span>
                )}
                {preview.skipped_debit_count > 0 && (
                  <span className="text-slate-500">
                    (Đã bỏ qua {preview.skipped_debit_count} giao dịch tiền ra)
                  </span>
                )}
              </div>
            )}

            {error && (
              <div className="mt-2 flex items-center gap-1.5 rounded border border-red-200 bg-red-50 px-2.5 py-1.5 text-xs text-red-700">
                <AlertCircle size={14} className="shrink-0" />
                <span>{error}</span>
              </div>
            )}
          </div>

          {/* Bước 2: Xem trước danh sách giao dịch */}
          {preview && (
            <div>
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-sky-100 bg-sky-50/60 px-3 py-2">
                <div className="text-[11px] font-bold uppercase text-sky-800">
                  Danh sách giao dịch tiền vào ({preview.total_rows} dòng)
                </div>
                <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                  <button
                    type="button"
                    onClick={() => setStatusFilter("ALL")}
                    className={`rounded px-2 py-0.5 font-semibold ${
                      statusFilter === "ALL"
                        ? "bg-slate-800 text-white"
                        : "bg-white text-slate-600 border border-slate-300"
                    }`}
                  >
                    Tất cả ({preview.total_rows})
                  </button>
                  <button
                    type="button"
                    onClick={() => setStatusFilter("READY")}
                    className={`rounded px-2 py-0.5 font-semibold ${
                      statusFilter === "READY"
                        ? "bg-emerald-600 text-white"
                        : "bg-white text-emerald-700 border border-emerald-200"
                    }`}
                  >
                    Hợp lệ ({preview.ready_count})
                  </button>
                  <button
                    type="button"
                    onClick={() => setStatusFilter("DUPLICATE")}
                    className={`rounded px-2 py-0.5 font-semibold ${
                      statusFilter === "DUPLICATE"
                        ? "bg-amber-600 text-white"
                        : "bg-white text-amber-700 border border-amber-200"
                    }`}
                  >
                    Trùng ({preview.duplicate_count})
                  </button>
                  {preview.invalid_count > 0 && (
                    <button
                      type="button"
                      onClick={() => setStatusFilter("INVALID")}
                      className={`rounded px-2 py-0.5 font-semibold ${
                        statusFilter === "INVALID"
                          ? "bg-red-600 text-white"
                          : "bg-white text-red-700 border border-red-200"
                      }`}
                    >
                      Lỗi ({preview.invalid_count})
                    </button>
                  )}
                </div>
              </div>

              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-left">
                  <thead className="bg-slate-100 text-[10px] font-semibold text-slate-600">
                    <tr>
                      <th className="w-8 px-2 py-1.5 text-center">
                        <input
                          type="checkbox"
                          checked={allReadyChecked}
                          onChange={(e) => toggleAllReady(e.target.checked)}
                          disabled={preview.ready_count === 0}
                        />
                      </th>
                      <th className="px-2 py-1.5">Ngày GD</th>
                      <th className="px-2 py-1.5">Mã GD</th>
                      <th className="px-2 py-1.5 text-right">Số tiền (+)</th>
                      <th className="px-2 py-1.5">Nội dung sao kê</th>
                      <th className="w-56 px-2 py-1.5">Cửa hàng (tùy chọn)</th>
                      <th className="w-24 px-2 py-1.5 text-center">Trạng thái</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredRows.length === 0 ? (
                      <tr>
                        <td colSpan={7} className="px-3 py-6 text-center text-xs text-slate-500">
                          Không có giao dịch nào phù hợp bộ lọc.
                        </td>
                      </tr>
                    ) : (
                      filteredRows.map((row) => {
                        const isReady = row.status === "READY";
                        return (
                          <tr
                            key={`${row.row_index}-${row.ref_number}`}
                            className="border-b border-slate-100 text-[11px] even:bg-amber-50/40 hover:bg-sky-50/50"
                          >
                            <td className="px-2 py-1.5 text-center">
                              <input
                                type="checkbox"
                                disabled={!isReady}
                                checked={!!selectedRowIndices[row.row_index]}
                                onChange={(e) =>
                                  setSelectedRowIndices((prev) => ({
                                    ...prev,
                                    [row.row_index]: e.target.checked,
                                  }))
                                }
                              />
                            </td>
                            <td className="whitespace-nowrap px-2 py-1.5 text-slate-700">
                              {row.raw_date}
                            </td>
                            <td className="whitespace-nowrap px-2 py-1.5 font-mono text-[10px] text-slate-600">
                              {row.ref_number}
                            </td>
                            <td className="whitespace-nowrap px-2 py-1.5 text-right font-semibold text-emerald-700">
                              {formatVNDFull(row.amount)}
                            </td>
                            <td className="max-w-md px-2 py-1.5 text-slate-700">
                              <div className="line-clamp-2">{row.description}</div>
                              {row.match_reason && (
                                <span className="mt-0.5 inline-block rounded bg-sky-100 px-1.5 py-0.2 text-[9px] font-semibold text-sky-700">
                                  Gợi ý: {row.match_reason}
                                </span>
                              )}
                            </td>
                            <td className="px-2 py-1.5">
                              <select
                                disabled={!isReady}
                                value={rowStoreMap[row.row_index] || ""}
                                onChange={(e) =>
                                  setRowStoreMap((prev) => ({
                                    ...prev,
                                    [row.row_index]: e.target.value,
                                  }))
                                }
                                className={inputCls}
                              >
                                <option value="">-- Chưa gán cửa hàng --</option>
                                {stores.map((st) => (
                                  <option key={st.store_id} value={st.store_id}>
                                    {st.code} - {st.name}
                                  </option>
                                ))}
                              </select>
                            </td>
                            <td className="whitespace-nowrap px-2 py-1.5 text-center">
                              {row.status === "READY" && (
                                <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-700">
                                  Sẵn sàng
                                </span>
                              )}
                              {row.status === "DUPLICATE" && (
                                <span className="rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-semibold text-amber-700">
                                  Đã nhập
                                </span>
                              )}
                              {row.status === "INVALID" && (
                                <span
                                  title={row.error || "Dữ liệu không hợp lệ"}
                                  className="rounded bg-red-100 px-1.5 py-0.5 text-[10px] font-semibold text-red-700"
                                >
                                  Lỗi
                                </span>
                              )}
                            </td>
                          </tr>
                        );
                      })
                    )}
                  </tbody>
                  <tfoot className="border-t border-slate-200 bg-slate-50 text-[10px] font-semibold text-slate-600">
                    <tr>
                      <td colSpan={3} className="px-2 py-1.5">
                        Đã chọn: {selectedReadyRows.length} / {preview.ready_count} giao dịch hợp lệ
                      </td>
                      <td className="px-2 py-1.5 text-right text-xs font-bold text-sky-800">
                        {formatVNDFull(selectedTotalAmount)}
                      </td>
                      <td colSpan={3} className="px-2 py-1.5 text-right text-slate-500">
                        Tất cả phiếu tạo mới sẽ ở trạng thái Chờ phân bổ (UNALLOCATED)
                      </td>
                    </tr>
                  </tfoot>
                </table>
              </div>
            </div>
          )}
        </div>

        {/* Footer Action Bar chuẩn CreateOrderForm */}
        <div className="flex items-center justify-between gap-3 border-t border-slate-300 bg-slate-100 px-3 py-2">
          <div className="text-[10px] text-slate-500">
            Hệ thống tự động bỏ qua giao dịch tiền ra và cảnh báo giao dịch đã nhập trước đó.
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={onClose}
              className="rounded bg-red-700 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-red-800"
            >
              Đóng
            </button>
            <button
              type="button"
              onClick={handleCommit}
              disabled={committing || parsing || selectedReadyRows.length === 0}
              className="inline-flex items-center gap-1.5 rounded bg-sky-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300"
            >
              {committing ? (
                <Loader2 size={13} className="animate-spin" />
              ) : (
                <CheckCircle2 size={13} />
              )}
              Nhập {selectedReadyRows.length > 0 ? `${selectedReadyRows.length} phiếu thu CK` : "sao kê"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

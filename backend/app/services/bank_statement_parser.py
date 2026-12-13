"""Parser for VietinBank (and generic Excel/CSV) bank account statements.

Reads .xlsx directly from OOXML zip (sharedStrings.xml + sheet1.xml) so files
exported by VietinBank eFAST with non-standard styles.xml colors never crash
openpyxl. Also supports .csv fallback.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
import unicodedata
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Optional, Tuple


_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}


@dataclass
class ParsedStatementRow:
    row_index: int
    transaction_date: Optional[datetime]
    raw_date: str
    description: str
    amount: float
    raw_amount: str
    balance: Optional[float]
    ref_number: str
    is_credit: bool
    error: Optional[str] = None


@dataclass
class ParsedStatementResult:
    bank_name: str
    account_number: Optional[str]
    account_holder: Optional[str]
    period_text: Optional[str]
    rows: List[ParsedStatementRow]
    skipped_debit_count: int = 0


def _normalize_text(text: str) -> str:
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFD", text)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    stripped = stripped.replace("đ", "d").replace("Đ", "D")
    return re.sub(r"\s+", " ", stripped).strip().lower()


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _read_xlsx_rows(file_bytes: bytes) -> List[List[str]]:
    """Read first worksheet of an .xlsx archive directly via XML, bypassing styles.xml."""
    with zipfile.ZipFile(io.BytesIO(file_bytes)) as zf:
        names = set(zf.namelist())
        shared_strings: List[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_root.findall("m:si", _NS):
                shared_strings.append(
                    "".join(t.text or "" for t in si.findall(".//m:t", _NS))
                )

        sheet_path = "xl/worksheets/sheet1.xml"
        if sheet_path not in names:
            candidates = sorted(
                n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
            )
            if not candidates:
                raise ValueError("File Excel không có sheet dữ liệu hợp lệ.")
            sheet_path = candidates[0]

        sheet_root = ET.fromstring(zf.read(sheet_path))
        raw_rows: List[List[str]] = []
        for row_el in sheet_root.findall(".//m:sheetData/m:row", _NS):
            cells: Dict[int, str] = {}
            max_col = -1
            for c_el in row_el.findall("m:c", _NS):
                ref = c_el.attrib.get("r", "")
                col_letters = re.sub(r"\d+", "", ref)
                if not col_letters:
                    continue
                col_idx = _col_letters_to_index(col_letters)
                max_col = max(max_col, col_idx)
                cell_type = c_el.attrib.get("t")
                v_el = c_el.find("m:v", _NS)
                val = ""
                if v_el is not None and v_el.text is not None:
                    if cell_type == "s":
                        s_idx = int(v_el.text)
                        val = shared_strings[s_idx] if 0 <= s_idx < len(shared_strings) else ""
                    else:
                        val = v_el.text
                else:
                    is_el = c_el.find("m:is", _NS)
                    if is_el is not None:
                        val = "".join(x.text or "" for x in is_el.findall(".//m:t", _NS))
                cells[col_idx] = val.strip()

            if max_col >= 0:
                row_vals = [cells.get(i, "") for i in range(max_col + 1)]
                if any(v != "" for v in row_vals):
                    raw_rows.append(row_vals)
        return raw_rows


def _read_csv_rows(file_bytes: bytes) -> List[List[str]]:
    text = None
    for enc in ("utf-8-sig", "utf-8", "cp1258", "latin-1"):
        try:
            text = file_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("Không thể giải mã file CSV.")
    reader = csv.reader(io.StringIO(text))
    return [[cell.strip() for cell in row] for row in reader if any(cell.strip() for cell in row)]


def _parse_amount(raw: str) -> Optional[float]:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    sign = 1.0
    if s.startswith("-"):
        sign = -1.0
        s = s[1:].strip()
    elif s.startswith("+"):
        s = s[1:].strip()
    s = re.sub(r"[^\d.,]", "", s)
    if not s:
        return None
    # VietinBank uses comma as thousands separator: "+5,000,000" or "+5,000,000.00"
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        if len(parts[-1]) == 3:
            s = s.replace(",", "")
        else:
            s = s.replace(",", ".")
    elif "." in s:
        parts = s.split(".")
        if len(parts[-1]) == 3 and len(parts) >= 2:
            s = s.replace(".", "")
    try:
        return round(sign * float(s), 2)
    except ValueError:
        return None


def _parse_datetime(raw: str) -> Optional[datetime]:
    s = (raw or "").strip()
    if not s:
        return None
    for fmt in (
        "%d/%m/%Y %H:%M:%S",
        "%d/%m/%Y %H:%M",
        "%d/%m/%Y",
        "%d-%m-%Y %H:%M:%S",
        "%d-%m-%Y",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d",
    ):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    return None


def _extract_metadata(rows: List[List[str]]) -> Tuple[str, Optional[str], Optional[str], Optional[str]]:
    bank_name = "VietinBank"
    account_number: Optional[str] = None
    account_holder: Optional[str] = None
    period_text: Optional[str] = None

    for row in rows[:10]:
        joined = " ".join(c for c in row if c)
        norm = _normalize_text(joined)
        if "vietinbank" in norm:
            bank_name = "VietinBank"
        elif "vietcombank" in norm:
            bank_name = "Vietcombank"
        elif "techcombank" in norm:
            bank_name = "Techcombank"
        elif "bidv" in norm:
            bank_name = "BIDV"
        elif "mbbank" in norm or "quan doi" in norm:
            bank_name = "MB Bank"

        # Pattern: "Số tài khoản: 101871845954 - MAI CHI TRUNG - Tài khoản thanh toán, Từ ngày 16/10/2026 đến ngày 17/10/2026"
        acc_match = re.search(r"số tài khoản\s*[:：]\s*([0-9A-Za-z]+)", joined, flags=re.IGNORECASE)
        if acc_match and not account_number:
            account_number = acc_match.group(1).strip()
            after_acc = joined[acc_match.end():]
            holder_match = re.match(r"\s*[-–]\s*([^-,]+)", after_acc)
            if holder_match:
                account_holder = holder_match.group(1).strip()

        period_match = re.search(
            r"(từ ngày\s+\d{1,2}/\d{1,2}/\d{4}\s+đến ngày\s+\d{1,2}/\d{1,2}/\d{4})",
            joined,
            flags=re.IGNORECASE,
        )
        if period_match and not period_text:
            period_text = period_match.group(1).strip()

    return bank_name, account_number, account_holder, period_text


def _find_header_row(rows: List[List[str]]) -> Tuple[int, Dict[str, int]]:
    for idx, row in enumerate(rows[:25]):
        norm_cells = [_normalize_text(c) for c in row]
        col_map: Dict[str, int] = {}
        for c_idx, cell in enumerate(norm_cells):
            if cell in ("ngay", "ngay gd", "ngay giao dich", "ngay hach toan") and "date" not in col_map:
                col_map["date"] = c_idx
            elif any(k in cell for k in ("noi dung", "dien giai", "mo ta")) and "description" not in col_map:
                col_map["description"] = c_idx
            elif any(k in cell for k in ("so tien gd", "so tien", "phat sinh co", "ghi co", "credit")) and "amount" not in col_map:
                col_map["amount"] = c_idx
            elif "so du" in cell and "balance" not in col_map:
                col_map["balance"] = c_idx
            elif any(k in cell for k in ("ma gd", "so chung tu", "ma giao dich", "ref")) and "ref" not in col_map:
                col_map["ref"] = c_idx

        if "date" in col_map and "description" in col_map and "amount" in col_map:
            return idx, col_map

    raise ValueError(
        "Không tìm thấy dòng tiêu đề sao kê hợp lệ (cần các cột: Ngày, Nội dung, Số tiền GD)."
    )


def _build_ref_number(
    explicit_ref: str,
    tx_date: Optional[datetime],
    amount: float,
    description: str,
) -> str:
    if explicit_ref:
        return explicit_ref.strip()
    ft_match = re.search(r"\b(FT\d{8,}[A-Z0-9]*)\b", description or "", flags=re.IGNORECASE)
    if ft_match:
        return ft_match.group(1).upper()
    dt_part = tx_date.strftime("%Y%m%d%H%M%S") if tx_date else "NODATE"
    digest = hashlib.sha1(
        f"{dt_part}|{amount:.2f}|{(description or '').strip()}".encode("utf-8")
    ).hexdigest()[:8].upper()
    return f"VTB-{dt_part}-{digest}"


def parse_bank_statement(
    file_bytes: bytes,
    filename: str,
    include_debits: bool = False,
) -> ParsedStatementResult:
    ext = (filename or "").lower().rsplit(".", 1)[-1] if "." in (filename or "") else ""
    if ext == "csv":
        raw_rows = _read_csv_rows(file_bytes)
    elif ext == "xlsx":
        raw_rows = _read_xlsx_rows(file_bytes)
    else:
        raise ValueError("Chỉ hỗ trợ file sao kê định dạng .xlsx hoặc .csv.")

    if not raw_rows:
        raise ValueError("File sao kê rỗng.")

    bank_name, account_number, account_holder, period_text = _extract_metadata(raw_rows)
    header_idx, col_map = _find_header_row(raw_rows)

    parsed_rows: List[ParsedStatementRow] = []
    skipped_debit_count = 0

    for offset, row in enumerate(raw_rows[header_idx + 1:], start=header_idx + 2):
        def _cell(key: str) -> str:
            c_idx = col_map.get(key)
            if c_idx is None or c_idx >= len(row):
                return ""
            return row[c_idx].strip()

        first_cell = row[0].strip() if row else ""
        if first_cell.startswith("*") or _normalize_text(first_cell).startswith("quy khach luu y"):
            break

        raw_date = _cell("date")
        description = _cell("description")
        raw_amount = _cell("amount")
        raw_balance = _cell("balance")
        explicit_ref = _cell("ref")

        if not raw_date and not description and not raw_amount:
            continue

        tx_date = _parse_datetime(raw_date)
        amount = _parse_amount(raw_amount)
        balance = _parse_amount(raw_balance) if raw_balance else None

        if amount is not None and amount < 0:
            skipped_debit_count += 1
            if not include_debits:
                continue

        error: Optional[str] = None
        if tx_date is None:
            error = "Ngày giao dịch không hợp lệ"
        elif amount is None or amount <= 0:
            error = "Số tiền giao dịch phải > 0"

        safe_amount = abs(amount) if amount is not None else 0.0
        ref_number = _build_ref_number(explicit_ref, tx_date, safe_amount, description)

        parsed_rows.append(
            ParsedStatementRow(
                row_index=offset,
                transaction_date=tx_date,
                raw_date=raw_date,
                description=description,
                amount=safe_amount,
                raw_amount=raw_amount,
                balance=balance,
                ref_number=ref_number,
                is_credit=(amount is not None and amount > 0),
                error=error,
            )
        )

    return ParsedStatementResult(
        bank_name=bank_name,
        account_number=account_number,
        account_holder=account_holder,
        period_text=period_text,
        rows=parsed_rows,
        skipped_debit_count=skipped_debit_count,
    )

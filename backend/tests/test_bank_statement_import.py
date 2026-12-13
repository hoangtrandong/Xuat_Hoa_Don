from pathlib import Path
from app.services.bank_statement_parser import parse_bank_statement


def test_parse_vietinbank_csv_credit_and_skip_debit():
    csv_content = (
        "Sao kê tài khoản, Số tài khoản: 101871845954 - MAI CHI TRUNG - Tài khoản thanh toán, Từ ngày 16/10/2026 đến ngày 17/10/2026\n"
        "STT,Ngày,Nội dung,Số tiền GD,Số dư\n"
        '1,17/10/2026 14:14:55,DANG THI CHUNG Chuyen tien (0973732720),"+5,000,000","43,950,780"\n'
        '2,16/10/2026 09:29:11,440D61016FF6782X NGUYEN HOANG QUAN chuyen tien FT26289891612567 (0973732720),"+9,000,000","40,978,780"\n'
        '3,16/10/2026 08:00:00,Phi dich vu eFAST,"-55,000","31,978,780"\n'
        "* Quý khách lưu ý\n"
    ).encode("utf-8-sig")

    result = parse_bank_statement(csv_content, "TKNH.csv")
    assert result.bank_name == "VietinBank"
    assert result.account_number == "101871845954"
    assert result.account_holder == "MAI CHI TRUNG"
    assert result.skipped_debit_count == 1
    assert len(result.rows) == 2

    r1, r2 = result.rows
    assert r1.amount == 5000000.0
    assert r1.error is None
    assert r1.ref_number.startswith("VTB-20261017141455-")

    assert r2.amount == 9000000.0
    assert r2.ref_number == "FT26289891612567"


def test_parse_real_vietinbank_sample_xlsx_if_present():
    sample_path = Path(r"C:\Users\ACER\Desktop\Data\TKNH.xlsx")
    if not sample_path.exists():
        return

    result = parse_bank_statement(sample_path.read_bytes(), sample_path.name)
    assert result.bank_name == "VietinBank"
    assert result.account_number == "101871845954"
    assert len(result.rows) == 2
    assert result.rows[0].amount == 5000000.0
    assert result.rows[1].amount == 9000000.0
    assert result.rows[1].ref_number == "FT26289891612567"

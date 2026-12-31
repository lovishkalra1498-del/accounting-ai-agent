"""Scanned bank statements and QuickBooks exports.

Run from the project root:  python -m pytest tests
No API calls: the picture reader is replaced by a fake one.
"""
import io
import sys
from types import SimpleNamespace

import openpyxl
import pandas as pd
import pdfplumber
import pytest

from src import photo_import
from src.importer import import_bank, import_gl
from src.pdf_import import extract_bank_pdf

STATEMENT = "tests/sample_statement.pdf"
TITLE = ["Sample Company", "General Ledger", "December 2026", ""]
GL_AMOUNT = TITLE + [
    ",Date,Transaction Type,Num,Name,Memo/Description,Split,Amount,Balance",
    "Checking,,,,,,,,",
    ",Beginning Balance,,,,,,,500.00",
    ',12/03/2026,Deposit,,Client A,Invoice payment,Sales,"1,250.00","1,750.00"',
    ",12/11/2026,Check,1186,Vendor B,,Office,-486.20,1263.80",
    "Total for Checking,,,,,,,$763.80,"]
GL_DEBIT_CREDIT = TITLE + [
    ",Date,Transaction Type,Num,Name,Memo/Description,Split,Debit,Credit,Balance",
    "Checking,,,,,,,,,",
    ',12/03/2026,Deposit,,Client A,Invoice payment,Sales,"1,250.00",,"1,250.00"',
    ",12/11/2026,Check,1186,Vendor B,,Office,,486.20,763.80",
    'Total for Checking,,,,,,,"$1,250.00",$486.20,']
REGISTER = [
    "Date,Ref No.,Payee,Memo,Payment,Deposit,Reconciliation Status,Balance,Type,Account",
    '12/03/2026,,Client A,Invoice payment,,"1,250.00",,1250.00,Deposit,Sales',
    "12/11/2026,1186,Vendor B,,486.20,,,763.80,Check,Office"]


def _csv(lines):
    return io.BytesIO("\n".join(lines).encode("utf-8"))


def _xlsx(lines, first_sheet=None):
    book = openpyxl.Workbook()
    sheet = book.active
    if first_sheet:
        sheet.append([first_sheet])
        sheet = book.create_sheet("Sheet1")
    for row in pd.read_csv(_csv(lines), header=None, dtype=str, names=range(10),
                           skip_blank_lines=False).itertuples(index=False):
        sheet.append([None if pd.isna(c) else c for c in row])
    out = io.BytesIO()
    book.save(out)
    return io.BytesIO(out.getvalue())


# ------------------------------------------------- QuickBooks exports

@pytest.mark.parametrize("make", [_csv, _xlsx])
@pytest.mark.parametrize("lines", [GL_AMOUNT, GL_DEBIT_CREDIT, REGISTER])
def test_every_quickbooks_export_reads_the_same(make, lines):
    gl = import_gl(make(lines))
    assert gl["date"].dt.strftime("%Y-%m-%d").tolist() == ["2026-12-03", "2026-12-11"]
    assert gl["debit"].tolist() == [1250.0, 0.0]
    assert gl["credit"].tolist() == [0.0, 486.2]
    # The second memo is blank, so the name stands in for it.
    assert gl["description"].tolist() == ["Invoice payment", "Vendor B"]
    assert gl["account"].tolist() == ["Cash", "Cash"]


def test_excel_dates_and_numbers_and_the_desktop_tips_sheet():
    book = openpyxl.load_workbook(_xlsx(REGISTER, first_sheet="QuickBooks Export Tips"))
    sheet = book["Sheet1"]
    sheet["A2"] = pd.Timestamp("2026-12-03").to_pydatetime()
    sheet["F2"] = 1250
    out = io.BytesIO()
    book.save(out)
    gl = import_gl(io.BytesIO(out.getvalue()))
    assert gl["debit"].tolist() == [1250.0, 0.0]
    assert str(gl["date"].iloc[0].date()) == "2026-12-03"


def test_plain_debit_credit_file_is_unchanged():
    gl = import_gl("data/gl_cash.csv")
    raw = pd.read_csv("data/gl_cash.csv")
    assert len(gl) == len(raw)
    assert gl["debit"].sum() == pytest.approx(raw["debit"].sum())
    assert gl["credit"].sum() == pytest.approx(raw["credit"].sum())
    assert gl["description"].tolist() == raw.sort_values("date")["description"].tolist()


def test_a_report_with_several_accounts_is_refused():
    lines = GL_AMOUNT + ["Sales,,,,,,,,",
                         ",12/03/2026,Deposit,,Client A,Invoice payment,Checking,1250.00,1250.00"]
    with pytest.raises(ValueError, match="several accounts: Checking, Sales"):
        import_gl(_csv(lines))


def test_excel_bank_file_and_unreadable_excel():
    bank = import_bank(_xlsx(["Date,Description,Debit,Credit",
                              "12/03/2026,ACH,,10.00", "12/04/2026,FEE,5.00,"]))
    assert bank["amount"].tolist() == [10.0, -5.0]
    with pytest.raises(ValueError, match="could not open that Excel"):
        import_gl(io.BytesIO(b"PK\x03\x04 not a workbook"))
    with pytest.raises(ValueError, match="old Excel file"):
        import_gl(io.BytesIO(b"\xd0\xcf\x11\xe0 old"))


# ------------------------------------------------- scanned statements

HEAD = "date,description,amount,confidence\n"


def _scan(*pages):
    """A PDF whose pages are only pictures, as a scanner makes it."""
    out = io.BytesIO()
    pages[0].save(out, format="PDF", save_all=True, append_images=pages[1:])
    return out.getvalue()


def _picture():
    with pdfplumber.open(STATEMENT) as pdf:
        return pdf.pages[0].to_image(resolution=100).original.convert("RGB")


@pytest.fixture
def reader(monkeypatch):
    """A fake Claude: gives back the replies in turn, keeps the asks."""
    asks, replies = [], []

    def create(**ask):
        asks.append(ask["messages"][0]["content"])
        return SimpleNamespace(stop_reason="end_turn",
                               content=[SimpleNamespace(text=replies[len(asks) - 1])])

    fake = SimpleNamespace(Anthropic=lambda api_key: SimpleNamespace(
        messages=SimpleNamespace(create=create)))
    monkeypatch.setitem(sys.modules, "anthropic", fake)
    monkeypatch.setattr(photo_import, "_api_key", lambda: "test")
    return SimpleNamespace(asks=asks, replies=replies)


def test_scanned_pdf_is_read_page_by_page(reader):
    reader.replies += [HEAD + "2026-11-05,RENT PAYMENT,-1450.00,sure\n"
                              "2026-11-03,PAYROLL DEPOSIT,3200.00,sure",
                       HEAD,
                       HEAD + "2026-11-15,BANK CHARGES,-28.75,unsure"]
    frame = extract_bank_pdf(_scan(_picture(), _picture(), _picture()))
    assert frame["amount"].tolist() == [3200.0, -1450.0, -28.75]
    assert frame["confidence"].tolist() == ["sure", "sure", "unsure"]
    assert len(reader.asks) == 3
    assert reader.asks[0][0]["source"]["media_type"] == "image/jpeg"
    assert "from 2026-11-03 to 2026-11-05" in reader.asks[2][1]["text"]


def test_a_page_that_cannot_be_read_stops_the_import(reader):
    reader.replies += [HEAD + "2026-11-03,PAYROLL DEPOSIT,3200.00,sure",
                       "Sorry, this page is too blurry."]
    with pytest.raises(ValueError, match="Page 2 of the scan"):
        extract_bank_pdf(_scan(_picture(), _picture()))


def test_pdf_with_text_makes_no_api_call(reader):
    frame = extract_bank_pdf(STATEMENT)
    assert len(frame) == 8
    assert round(frame["amount"].sum(), 2) == 3623.92
    assert reader.asks == []


def test_scan_without_a_key_says_so(monkeypatch):
    monkeypatch.setattr(photo_import, "_api_key", lambda: None)
    with pytest.raises(ValueError, match="needs the Anthropic API key"):
        extract_bank_pdf(_scan(_picture()))

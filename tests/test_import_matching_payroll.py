"""Tests for the CSV / PDF importers, matching, payroll and restore.

Run: python -m pytest tests/test_import_matching_payroll.py
"""
import io
import json
import math
from types import SimpleNamespace

import pandas as pd
import pytest

from src import (advisor, ai_reply, anomalies, bundles, card_rec, cashflow,
                 chat, client_portal, flex_import, invoice_import, pdf_import,
                 photo_import, receipt_import, reviewer)
from src.ap_ar import reconcile_ap_ar
from src.duplicates import find_duplicate_warnings
from src.explain import digits_of, find_near_misses
from src.importer import clean_number, import_bank, import_gl
from src.match import match_exact
from src.payroll import compute_paycheck, federal_withholding
from src.payroll_states import state_withholding


# ---------------------------------------------------------------- keys

@pytest.mark.parametrize("module", [chat, advisor])
def test_api_key_is_read_from_the_environment(module, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-value")
    assert module._api_key() == "test-value"


@pytest.mark.parametrize("module", [chat, advisor])
def test_missing_api_key_is_none_not_a_crash(module, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert module._api_key() is None


# ---------------------------------------------------------- CSV import

def _bank(text):
    return import_bank(io.BytesIO(text.encode("utf-8")))


def test_day_first_file_uses_one_order_for_every_row():
    out = _bank("Date,Narration,Amount\n"
                "03/10/2026,RENT,-500\n25/10/2026,SALE,900\n")
    assert list(out["date"].dt.strftime("%Y-%m-%d")) == [
        "2026-10-03", "2026-10-25"]


def test_month_first_and_iso_files_are_unchanged():
    us = _bank("Date,Description,Amount\n10/03/2026,A,1\n10/25/2026,B,2\n")
    iso = _bank("Date,Description,Amount\n2026-10-03,A,1\n2026-10-25,B,2\n")
    want = ["2026-10-03", "2026-10-25"]
    assert list(us["date"].dt.strftime("%Y-%m-%d")) == want
    assert list(iso["date"].dt.strftime("%Y-%m-%d")) == want


@pytest.mark.parametrize("text,signed,value", [
    ("500.00-", False, -500.0), ("(500.00)", False, -500.0),
    ("-$1,250.50", False, -1250.5), ("500.00 Dr", True, -500.0),
    ("500.00DR", True, -500.0), ("500.00 Cr", True, 500.0),
    ("500.00 Dr", False, 500.0), ("", False, None), ("n/a", False, None),
])
def test_clean_number(text, signed, value):
    assert clean_number(text, signed=signed) == value


def test_bank_amount_column_with_dr_cr():
    out = _bank("Date,Particulars,Amount\n"
                "01-04-2026,RENT,500.00 Dr\n02-04-2026,SALE,900.00 Cr\n")
    assert list(out["amount"]) == [-500.0, 900.0]


def test_title_lines_above_the_headings():
    out = _bank("Acme Ltd\nStatement for October\n\n"
                "Date,Description,Debit,Credit\n"
                "2026-10-01,RENT,500.00,\n2026-10-02,SALE,,900.00\n")
    assert list(out["amount"]) == [-500.0, 900.0]


def test_money_out_column_printed_with_minus_signs():
    out = _bank("Date,Description,Debit,Credit\n"
                "2026-10-01,RENT,-500.00,\n2026-10-02,SALE,,900.00\n")
    assert list(out["amount"]) == [-500.0, 900.0]


def test_nothing_usable_is_a_clear_error():
    with pytest.raises(ValueError, match="could not read any transactions"):
        _bank("Date,Description,Amount\nxx,RENT,yy\n")
    with pytest.raises(ValueError, match="could not read any entries"):
        import_gl(io.BytesIO(b"Date,Description,Debit,Credit\nxx,A,1,\n"))


# ---------------------------------------------------------- PDF import

class _Pdf:
    def __init__(self, *lines):
        self.pages = [SimpleNamespace(
            extract_text=lambda: "\n".join(lines))]


def _pdf_amounts(*lines):
    return [r["amount"] for r in pdf_import._rows_from_lines(_Pdf(*lines))]


def test_running_balance_is_not_taken_as_the_amount():
    assert _pdf_amounts(
        "Date Description Amount Balance",
        "Opening balance 1,000.00",
        "10/01/2026 RENT 500.00 500.00",
        "10/02/2026 CUSTOMER DEPOSIT 900.00 1,400.00",
        "10/03/2026 BANK FEE 15.00 1,385.00",
    ) == [-500.0, 900.0, -15.0]


def test_newest_first_statement():
    assert _pdf_amounts(
        "Date Description Amount Balance",
        "10/03/2026 BANK FEE 15.00 1,385.00",
        "10/02/2026 CUSTOMER DEPOSIT 900.00 1,400.00",
        "10/01/2026 RENT 500.00 500.00",
    )[:2] == [-15.0, 900.0]


@pytest.mark.parametrize("printed,value", [
    ("50.00", 50.0), ("-50.00", -50.0), ("50.00-", -50.0),
    ("(50.00)", -50.0), ("$-50.00", -50.0), ("-$50.00", -50.0),
    ("50.00 DR", -50.0), ("50.00 CR", 50.0),
])
def test_single_amount_signs(printed, value):
    assert _pdf_amounts("10/01/2026 CARD 1021 " + printed) == [value]


def test_debit_credit_balance_columns():
    assert _pdf_amounts("10/01/2026 RENT 500.00 0.00 500.00",
                        "10/02/2026 SALE 0.00 900.00 1,400.00",
                        ) == [-500.0, 900.0]


def test_gl_lines_with_running_balance_and_with_two_columns():
    rows = flex_import._gl_records_from_lines(_Pdf(
        "Date Description Amount Balance",
        "10/01/2026 SALE 900.00 900.00",
        "10/02/2026 RENT 500.00 400.00"))
    assert (rows[1]["debit"], rows[1]["credit"]) == (0.0, 500.0)
    rows = flex_import._gl_records_from_lines(_Pdf(
        "10/01/2026 SALE 900.00 0.00", "10/02/2026 RENT 0.00 500.00"))
    assert [(r["debit"], r["credit"]) for r in rows] == [
        (900.0, 0.0), (0.0, 500.0)]


# ------------------------------------------------------- photo readers

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 8
JPG = b"\xff\xd8\xff" + b"0" * 8


@pytest.mark.parametrize("read", [
    photo_import._read_source, flex_import._read_image,
    invoice_import._read_source, receipt_import._read_source])
def test_jpeg_saved_as_png_is_sent_as_jpeg(read):
    upload = SimpleNamespace(name="scan.png", type="image/png",
                             getvalue=lambda: JPG)
    assert read(upload) == (JPG, "image/jpeg")
    assert read(PNG) == (PNG, "image/png")


def test_a_cut_off_reply_is_refused():
    block = SimpleNamespace(text="date,description,amount\n2026-10-01,A,1")
    whole = SimpleNamespace(stop_reason="end_turn", content=[block])
    cut = SimpleNamespace(stop_reason="max_tokens", content=[block])
    assert ai_reply.reply_text(whole) == block.text
    with pytest.raises(ValueError, match="too long"):
        ai_reply.reply_text(cut)


def test_blank_receipt_description_stays_blank():
    out = receipt_import._parse_reply(
        "vendor,date,total,tax,description,confidence\n"
        "Staples,2026-10-01,42.10,,,sure\n")
    assert out.loc[0, "description"] == ""
    assert out.loc[0, "total"] == 42.10


# ------------------------------------------------------------ matching

def _lines(*rows):
    return pd.DataFrame([{"date": pd.Timestamp(d), "description": t,
                          "amount": a} for d, t, a in rows])


def test_each_line_is_matched_once():
    bank = _lines(("2026-10-01", "FEE", -15.0), ("2026-10-01", "FEE", -15.0))
    gl = _lines(("2026-10-01", "BANK FEE", -15.0))
    matched, unmatched = match_exact(bank, gl)
    assert (len(matched), len(unmatched)) == (1, 1)
    matched, unmatched = match_exact(bank, bank)
    assert (len(matched), len(unmatched)) == (2, 0)


def test_transposed_digits_look_at_the_cents():
    assert digits_of(45.10) != digits_of(45.30)
    assert digits_of(1250.0) == digits_of(1205.0)


def test_opposite_sign_is_named_as_that():
    out = find_near_misses(_lines(("2026-10-01", "RENT", -500.0)),
                           _lines(("2026-10-01", "RENT", 500.0)))
    assert "opposite sign" in out.loc[0, "possible_reason"]


def _apar(invoices, payments):
    inv = pd.DataFrame(invoices, columns=["date", "party", "invoice_no", "amount"])
    pay = pd.DataFrame(payments, columns=["date", "party", "reference", "amount"])
    return reconcile_ap_ar(inv, pay)


def test_blank_invoice_numbers_do_not_match_each_other():
    detail, _open, unmatched = _apar(
        [("2026-10-01", "Acme", None, 100.0), ("2026-10-02", "Beta", "B-1", 50.0)],
        [("2026-10-03", "Zenith", float("nan"), 700.0)])
    assert list(detail["status"]) == ["Unpaid", "Unpaid"]
    assert len(unmatched) == 1


def test_number_column_read_as_decimals_still_matches():
    detail, _open, _un = _apar([("2026-10-01", "Acme", 1001.0, 100.0)],
                               [("2026-11-30", "Acme", "1001", 100.0)])
    assert list(detail["status"]) == ["Paid in full"]


def test_same_invoice_number_at_two_vendors():
    detail, _open, _un = _apar(
        [("2026-10-01", "Acme", "INV-1", 100.0), ("2026-10-01", "Beta", "INV-1", 250.0)],
        [("2026-10-05", "Acme", "INV-1", 100.0)])
    assert list(detail["status"]) == ["Paid in full", "Unpaid"]


def test_two_equal_payments_clear_two_equal_invoices():
    detail, _open, _un = _apar(
        [("2026-10-01", "Acme", "A-1", 100.0), ("2026-10-02", "Acme", "A-2", 100.0)],
        [("2026-10-03", "Acme", "", 100.0), ("2026-10-04", "Acme", "", 100.0)])
    assert list(detail["status"]) == ["Paid in full", "Paid in full"]


def test_blank_invoice_numbers_are_not_duplicates():
    nan = float("nan")
    rows = [{"vendor": "Acme", "amount": 10, "date": "2026-01-01", "invoice_no": nan},
            {"vendor": "Acme", "amount": 90, "date": "2026-06-01", "invoice_no": nan}]
    assert find_duplicate_warnings(rows) == []
    rows[0]["invoice_no"], rows[1]["invoice_no"] = 1001.0, "1001"
    assert [w["level"] for w in find_duplicate_warnings(rows)] == ["STRONG"]


@pytest.mark.parametrize("module", [anomalies, bundles, card_rec, reviewer])
def test_blank_and_bracketed_numbers(module):
    assert module._num(math.nan) is None
    assert module._num("(123.45)") == -123.45
    assert module._num("$1,000.50") == 1000.5


def test_blank_dates_do_not_crash():
    for read in (anomalies._parse_date, bundles._date,
                 card_rec._parse_date, cashflow.parse_day):
        assert read(pd.NaT) is None


# ------------------------------------------------------------- payroll

@pytest.mark.parametrize("status,annual,tax", [
    # Pub 15-T (2025), Step 2 Checkbox schedules: tax at the start
    # of a band, from the published annual tables.
    ("single", 31738, 2789.25), ("single", 59175, 8825.50),
    ("mfj", 63475, 5578.50), ("mfj", 118350, 17651.00),
    ("hoh", 43675, 3721.00), ("hoh", 62925, 7956.00),
])
def test_step2_checkbox_uses_the_checkbox_table(status, annual, tax):
    got = federal_withholding(annual, 1, status, step2_checked=True,
                              tax_year=2025)
    assert got["withholding"] == pytest.approx(tax, abs=0.15)


def test_step2_not_checked_is_unchanged():
    got = federal_withholding(54875 + 8600, 1, "single", tax_year=2025)
    assert got["withholding"] == pytest.approx(5578.50, abs=0.01)


def test_north_carolina_uses_the_withholding_tables():
    # NC-30 (2025): 4.35%, and 12,750 for single AND married.
    for status, deduction in (("single", 12750), ("mfj", 12750), ("hoh", 19125)):
        amount, _steps, state = state_withholding("NC", 5000, 12, status,
                                                   tax_year=2025)
        assert state == "ok"
        assert amount == round((60000 - deduction) * 0.0435 / 12, 2)


def _ledger_row(day, gross, **extra):
    pay = compute_paycheck("salary", annual_salary=gross * 12,
                           periods_per_year=12, tax_year=2025)
    state = round(gross * 0.0307, 2)
    row = {"pay_date": day, "employee": "Pat Lee", "state": "PA",
           "gross": pay["gross"], "federal": pay["federal"],
           "social_security": pay["social_security"],
           "medicare": pay["medicare"], "state_tax": state,
           "net": round(pay["net"] - state, 2)}
    row.update(extra)
    return row


def test_state_tax_is_not_flagged_as_a_wrong_net():
    assert reviewer.review_payroll_ledger([_ledger_row("2025-01-31", 5000)]) == []
    wrong = reviewer.review_payroll_ledger(
        [_ledger_row("2025-01-31", 5000, net=9999)])
    assert len(wrong) == 1


def test_year_to_date_restarts_each_year_and_follows_pay_dates():
    def row(day, gross, ss, medicare):
        return {"pay_date": day, "employee": "Pat Lee", "gross": gross,
                "social_security": ss, "medicare": medicare}
    december = row("2025-12-31", 170000, 10540.00, 2465.00)
    january = row("2026-01-31", 10000, 620.00, 145.00)
    assert reviewer.review_payroll_ledger([december, january]) == []
    # Saved out of order: the later check is the one that hits the cap.
    second = row("2025-06-30", 10000, 378.20, 145.00)
    first = row("2025-03-31", 170000, 10540.00, 2465.00)
    assert reviewer.review_payroll_ledger([second, first]) == []


# ------------------------------------------------------- client portal

def _portal():
    S = {}
    client_portal.portal_init(S)
    cid = client_portal.portal_add_client(S, "Maple Retail")
    return S, cid


def test_restore_accepts_a_file_saved_by_excel():
    S, _cid = _portal()
    text = client_portal.portal_requests_csv(S)
    count = len(S["portal_requests"])
    assert count > 0
    data = client_portal.portal_csv_text(text.encode("utf-8-sig"))
    assert client_portal.portal_restore_requests_csv(S, data) == (1, count)
    assert client_portal.portal_csv_text("Café".encode("cp1252")) == "Café"


def test_restore_with_unknown_status_and_wrong_file():
    S, cid = _portal()
    client_portal.portal_restore_requests_csv(
        S, "req_id,client_id,client_name,item,status\n"
           "REQ-1,%s,Maple,Bank statements,\n"
           "REQ-2,%s,Maple,Payroll,Done\n" % (cid, cid))
    assert {r["status"] for r in S["portal_requests"]} == {"Requested"}
    before = json.dumps(S["portal_requests"])
    with pytest.raises(ValueError, match="Nothing was changed"):
        client_portal.portal_restore_requests_csv(S, "a,b\n1,2\n")
    assert json.dumps(S["portal_requests"]) == before


# ------------------------------------------------------------ call card

def _app_functions(*names):
    """The named top-level helpers of app.py, without starting the
    Streamlit page."""
    import ast
    import os
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "src" / "app.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = [n for n in tree.body
             if isinstance(n, ast.FunctionDef) and n.name in names]
    assert len(found) == len(names)
    space = {"os": os}
    exec(compile(ast.Module(found, []), str(path), "exec"), space)
    return [space[name] for name in names]


def test_local_call_mode_is_off_unless_the_app_is_started_with_it(monkeypatch):
    allowed, = _app_functions("_local_call_allowed")
    monkeypatch.delenv("MIRA_LOCAL_CALL", raising=False)
    assert allowed() is False
    monkeypatch.setenv("MIRA_LOCAL_CALL", "1")
    assert allowed() is True


def test_uploaded_text_cannot_end_the_call_script():
    dump, = _app_functions("_json_for_script")
    value = {"prompt": "Vendor </script><script>alert(1)</script>"}
    assert "</script" not in dump(value)
    assert json.loads(dump(value)) == value

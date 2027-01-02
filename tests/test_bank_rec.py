"""Bank reconciliation tests.  Run: python -m pytest tests/test_bank_rec.py"""
import io
import os
import sys

import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src import bank_rec as br
from src.clean import load_bank, load_gl
from src.close_pack import build_evidence_pack
from src.demo_rec import run_demo_rec
from src.reconcile import tie_out
from src.reviewer import review_tie_out
from src.workspace import apply_workspace, parse_workspace, workspace_bytes

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BAL = dict(statement_opening=10000, statement_ending=23212.68,
           gl_opening=10000, gl_ending=24605.50,
           statement_date="2026-10-31")


def frame(rows):
    df = pd.DataFrame(rows, columns=["date", "description", "amount"])
    df["date"] = pd.to_datetime(df["date"])
    df["amount"] = df["amount"].astype(float)
    return df


@pytest.fixture
def files():
    return (load_bank(os.path.join(ROOT, "data/bank.csv")),
            load_gl(os.path.join(ROOT, "data/gl_cash.csv")))


def check(rec, item):
    c = rec["checks"]
    return c[c["item"] == item].iloc[0]["result"]


def test_sample_month_agrees_but_still_has_entries_to_record(files):
    rec = br.reconcile_bank(*files, **BAL)
    amounts = dict(zip(rec["proof"]["item"], rec["proof"]["amount"]))
    assert amounts["Adjusted bank balance"] == 24612.68
    assert amounts["Adjusted book balance"] == 24612.68
    assert rec["unexplained"] == 0
    assert rec["status"] == br.OPEN_ITEMS      # fee + interest not booked
    assert review_tie_out(rec["proof"].to_dict("records")) == []


def test_reconciled_once_fee_and_interest_are_booked(files):
    bank, gl = files
    booked = frame([("2026-10-15", "BANK FEE", -35),
                    ("2026-10-27", "INTEREST EARNED", 42.18)])
    rec = br.reconcile_bank(bank, pd.concat([gl, booked]),
                            **{**BAL, "gl_ending": 24612.68})
    assert rec["status"] == br.RECONCILED


@pytest.mark.parametrize("row", range(10))
def test_any_missing_bank_line_is_caught(files, row):
    bank, gl = files
    rec = br.reconcile_bank(bank.drop(index=row), gl, **BAL)
    assert rec["status"] == br.DOES_NOT_TIE
    assert rec["unexplained"] == pytest.approx(bank.loc[row, "amount"])
    assert check(rec, "All bank lines present") == "Fail"


@pytest.mark.parametrize("row", range(10))
def test_any_missing_gl_line_is_caught(files, row):
    bank, gl = files
    rec = br.reconcile_bank(bank, gl.drop(index=row), **BAL)
    assert rec["status"] == br.DOES_NOT_TIE
    assert check(rec, "All GL lines present") == "Fail"


def test_fake_gl_line_not_in_the_balance_is_caught(files):
    bank, gl = files
    fake = frame([("2026-10-20", "JUNK", 99999.99)])
    rec = br.reconcile_bank(bank, pd.concat([gl, fake]), **BAL)
    assert rec["unexplained"] == 99999.99
    assert rec["status"] == br.DOES_NOT_TIE


def test_fake_gl_line_inside_the_balance_is_flagged_not_reconciled(files):
    """Arithmetic cannot catch this one; the stale flag must."""
    bank, gl = files
    fake = frame([("2026-10-20", "JUNK", 99999.99)])
    rec = br.reconcile_bank(bank, pd.concat([gl, fake]),
                            **{**BAL, "gl_ending": 24605.50 + 99999.99})
    assert rec["unexplained"] == 0
    assert rec["status"] == br.OPEN_ITEMS
    item = rec["open_items"].query("description == 'JUNK'").iloc[0]
    assert "11 days old" in item["flag"]


@pytest.mark.parametrize("gone", ["statement_ending", "gl_ending",
                                  "statement_date"])
def test_missing_balance_is_never_reconciled(files, gone):
    rec = br.reconcile_bank(*files, **{**BAL, gone: None})
    assert rec["status"] == br.NOT_VERIFIED
    assert rec["unexplained"] is None
    assert pd.isna(rec["proof"]["amount"].iloc[-1])
    assert review_tie_out(rec["proof"].to_dict("records"))


def test_old_style_call_no_longer_claims_zero(files):
    assert pd.isna(tie_out(*files)["amount"].iloc[-1])


def test_zero_and_overdrawn_balances_are_real_numbers():
    b = frame([("2026-10-02", "RENT", -100)])
    rec = br.reconcile_bank(b, b, 0, 0, "2026-10-31", 100, 100)
    assert rec["status"] == br.RECONCILED
    rec = br.reconcile_bank(b, b, -100, -100, "2026-10-31", 0, 0)
    assert rec["status"] == br.RECONCILED


def test_unknown_bank_payment_is_flagged():
    b = frame([("2026-10-02", "WIRE TO COFFEE LLC", -100)])
    rec = br.reconcile_bank(b, frame([("2026-10-02", "X", 1)]).iloc[:0],
                            0, 100, "2026-10-31")
    assert rec["status"] == br.OPEN_ITEMS
    assert rec["open_items"].iloc[0]["type"] == "Bank payment not in books"
    assert rec["open_items"].iloc[0]["flag"]


def test_next_month_closes_last_months_open_items(files):
    """October's file, exactly as downloaded, closes November."""
    october = br.reconcile_bank(*files, **BAL)
    csv = october["carry_forward"].to_csv(index=False,
                                          date_format="%Y-%m-%d")
    carry = br.read_prior_items(io.StringIO(csv))
    assert len(carry) == 4
    bank = frame([("2026-11-03", "DEPOSIT", 2000),
                  ("2026-11-09", "CHECK #1042", -600)])
    gl = frame([("2026-11-01", "BANK FEE OCT", -35),
                ("2026-11-01", "INTEREST EARNED OCT", 42.18)])
    bal = dict(statement_ending=24612.68, gl_ending=24612.68,
               statement_opening=23212.68, gl_opening=24605.50,
               statement_date="2026-11-30")
    rec = br.reconcile_bank(bank, gl, prior_items=carry, **bal)
    assert (rec["matched"]["match_type"] == "Prior period").sum() == 4
    assert rec["status"] == br.RECONCILED
    assert len(rec["carry_forward"]) == 0
    # one item still open: stays outstanding, still ties
    rec = br.reconcile_bank(bank.iloc[:1], gl, prior_items=carry,
                            **{**bal, "statement_ending": 25212.68})
    assert rec["unexplained"] == 0
    assert rec["carry_forward"]["description"].tolist() == [
        "CHECK 1042 - OUTSTANDING CHECK"]


def test_forgetting_last_months_items_is_caught():
    bank = frame([("2026-11-09", "CHECK #1042", -600)])
    rec = br.reconcile_bank(bank, bank.iloc[:0], 400, 400, "2026-11-30")
    assert rec["status"] == br.DOES_NOT_TIE


def test_unreadable_prior_row_is_an_error():
    with pytest.raises(ValueError):
        br.read_prior_items(io.StringIO(
            "date,description,amount\n2026-10-30,CHECK 9,oops\n"))


def test_different_check_numbers_never_pair():
    prior = frame([("2026-09-30", "CHECK 1042 ACME", -600)])
    bank = frame([("2026-10-05", "CHECK 1043 ACME", -600)])
    rec = br.reconcile_bank(bank, bank.iloc[:0], 0, 0, "2026-10-31",
                            prior_items=prior)
    assert len(rec["matched"]) == 0


def test_lines_after_the_statement_date_are_left_out(files):
    bank, gl = files
    late = frame([("2026-11-01", "NOVEMBER RENT", -3200)])
    rec = br.reconcile_bank(bank, pd.concat([gl, late]), **BAL)
    assert rec["unexplained"] == 0
    assert check(rec, "Cut-off") == "Note"


def test_cents_do_not_drift():
    b = frame([("2026-10-02", "A%d" % i, 0.1) for i in range(30)])
    rec = br.reconcile_bank(b, b, 3, 3, "2026-10-31", 0, 0)
    assert rec["status"] == br.RECONCILED


def test_runs_saved_by_the_old_version_are_not_trusted():
    old = pd.DataFrame([{"item": br.UNEXPLAINED, "amount": 0.0}])
    assert br.saved_status({"proof": old})[0] == br.NOT_VERIFIED


@pytest.mark.parametrize("bal", [BAL, {}])
def test_status_survives_save_restore_and_reaches_the_pdf(files, bal):
    rec = br.reconcile_bank(*files, **bal)
    session = {"result": {"proof": rec["proof"], "smart": rec["matched"],
                          "rec_checks": rec["checks"]}}
    ws, err = parse_workspace(workspace_bytes(session))
    assert err is None
    back = {}
    apply_workspace(back, ws)
    assert br.saved_status(back["result"])[0] == rec["status"]
    pdf = build_evidence_pack(back, [("Bank", "open", "x")], None, [], {}, 0)
    assert rec["status"].encode() in pdf


def test_demo_ties_to_its_own_balances():
    assert run_demo_rec()["unexplained"] == 0


def test_assistant_reports_the_same_status_as_the_page(files):
    from src.tools import ToolContext, _tool_bank

    bank, gl = files
    stmt = {"frame": bank}
    gl_up = {"frame": gl.assign(debit=gl["amount"].clip(lower=0),
                                credit=-gl["amount"].clip(upper=0))}
    ctx = ToolContext({"stmt_result": stmt, "topflex_gl": gl_up})
    assert br.NOT_VERIFIED in str(_tool_bank(ctx, {}))
    rec = br.reconcile_bank(bank, gl, **BAL)
    ctx = ToolContext({"stmt_result": stmt, "topflex_gl": gl_up, "result": {
        "proof": rec["proof"], "smart": rec["matched"],
        "rec_checks": rec["checks"], "rec_bank": rec["bank"],
        "rec_gl": rec["gl"], "rec_bank_only": rec["unmatched_bank"],
        "rec_book_only": rec["unmatched_gl"]}})
    assert br.OPEN_ITEMS in str(_tool_bank(ctx, {}))

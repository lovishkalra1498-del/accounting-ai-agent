"""One user's data must never reach another user.
Runs the whole app twice, side by side."""
import datetime
import hashlib
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
AppTest = pytest.importorskip("streamlit.testing.v1").AppTest

BANK = b"date,description,amount\n2026-10-02,ALICE SECRET CLIENT,500\n"
GL = (b"date,description,debit,credit,account\n"
      b"2026-10-02,ALICE SECRET CLIENT,500,0,Cash\n")
REC = (b"item,type,monthly_amount,account_debit,account_credit\n"
       b"Alice Secret Rent,accrual,100,Rent,Payable\n")
BOB_BANK = BANK.replace(b"ALICE SECRET CLIENT", b"BOB SALE")
BOB_GL = GL.replace(b"ALICE SECRET CLIENT", b"BOB SALE")


@pytest.fixture(autouse=True)
def in_app_folder(monkeypatch):
    monkeypatch.chdir(ROOT)


def snapshot():
    out = {}
    for folder in ("data", "output"):
        for name in os.listdir(os.path.join(ROOT, folder)):
            path = os.path.join(ROOT, folder, name)
            with open(path, "rb") as f:
                out[path] = hashlib.sha256(f.read()).hexdigest()
    return out


def visitor(page):
    at = AppTest.from_file(os.path.join(ROOT, "src/app.py"),
                           default_timeout=120).run()
    at.button(key="mira_demo_entry_btn").click().run()
    return show(at, page)


def show(at, page):
    at.session_state["_page"] = page
    at.run()
    assert not at.exception, at.exception[0].value
    return at


def close(at, bank, gl, rec=None):
    at.file_uploader[0].upload("bank.csv", bank, "text/csv")
    at.file_uploader[1].upload("gl.csv", gl, "text/csv")
    if rec:
        at.file_uploader[2].upload("rec.csv", rec, "text/csv")
    for k, v in (("rec_s_end", 500.0), ("rec_g_end", 500.0)):
        at.number_input(key=k).set_value(v)
    at.date_input(key="rec_date").set_value(datetime.date(2026, 10, 31))
    next(b for b in at.button if b.label == "Run").click().run()
    assert not at.exception, at.exception[0].value
    return at.session_state["result"]


def test_close_data_and_journals_stay_with_their_owner():
    before = snapshot()
    alice = visitor("Month-End Close")
    hers = close(alice, BANK, GL, REC)
    assert len(hers["journals"]) == 1

    bob = visitor("Month-End Close")
    his = close(bob, BOB_BANK, BOB_GL)          # no recurring file
    assert len(his["journals"]) == 0
    assert "ALICE" not in str({k: str(v) for k, v in his.items()}).upper()
    assert "recurring_csv" not in bob.session_state
    assert snapshot() == before                 # nothing written to disk


def test_payroll_stays_with_its_owner():
    before = snapshot()
    alice = visitor("Payroll")
    alice.text_input(key="pay_emp_name").set_value("Alice Secret")
    alice.number_input(key="pay_rate").set_value(30.0)
    alice.button(key="pay_calc").click().run()
    alice.button(key="pay_save").click().run()
    assert not alice.exception
    assert len(alice.session_state["pay_ledger"]) == 1

    bob = visitor("Payroll")
    assert len(bob.session_state["pay_ledger"]) == 0
    for page in ("Reports", "Cash-Flow Lookahead", "Dashboard"):
        show(bob, page)
    assert snapshot() == before                 # nothing written to disk

    alice.button(key="pay_undo").click().run()
    assert not alice.exception
    assert len(alice.session_state["pay_ledger"]) == 0


def test_a_restored_workspace_opens(tmp_path):
    from src.workspace import (apply_workspace, parse_workspace,
                               workspace_bytes)
    alice = visitor("Month-End Close")
    result = close(alice, BANK, GL, REC)
    ws, err = parse_workspace(workspace_bytes({
        "result": result,
        "recurring_csv": alice.session_state["recurring_csv"]}))
    assert err is None
    back = visitor("Month-End Close")
    state = {}
    apply_workspace(state, ws)
    for k, v in state.items():
        back.session_state[k] = v
    show(back, "Month-End Close")
    show(back, "Reports")
    assert "Alice Secret Rent" in back.session_state["recurring_csv"]


def test_ap_review_page_grades_itself_clean():
    at = visitor("AP Review")
    at.button(key="ap_run_btn").click().run()
    assert not at.exception
    got = {m.label: m.value for m in at.metric}
    assert got["Traps planted"] == got["Traps caught"] == "7"
    assert got["Clean invoices passed"] == "7"
    assert got["Unsafe auto-approvals"] == "0"
    at.button(key="ap_review_btn").click().run()
    assert not at.exception

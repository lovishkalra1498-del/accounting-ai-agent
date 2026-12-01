import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.explain import explain_unmatched, find_near_misses
from src.importer import import_bank, import_gl
import io
import pandas as pd
import streamlit as st
from src.clean import load_bank, load_gl
from src.match import match_exact
from src.recurring import make_journals
from src.smart_match import smart_match
from src.reconcile import tie_out, aging

st.set_page_config(page_title="Accounting AI Agent", page_icon="🧾", layout="centered")

st.markdown(
    """
    <div style="background: linear-gradient(135deg, #14665a, #0d4d44); padding: 28px 32px; border-radius: 12px; margin-bottom: 20px;">
        <div style="color: #ffffff; font-size: 2.3rem; font-weight: 700; line-height: 1.2;">Accounting AI Agent</div>
        <div style="color: #cfe8e2; font-size: 1.05rem; margin-top: 8px;">Bank reconciliation &amp; month-end close, without the headache.<br/>AI drafts - you review and decide.</div>
    </div>
    """,
    unsafe_allow_html=True,
)
st.write("Upload your bank file and GL cash file, then click Run. "
         "The agent matches the lines, proves the tie-out, and drafts your recurring journals. "
         "All journals are drafts - the accountant reviews and approves.")

bank_file = st.file_uploader("1. Bank file (bank.csv)", type="csv")
gl_file = st.file_uploader("2. GL cash file (gl_cash.csv)", type="csv")
recurring_file = st.file_uploader("3. Recurring tasks file (recurring.csv) - optional", type="csv")

if st.button("Run"):
    if bank_file is None or gl_file is None:
        st.warning("Please upload at least the bank file and the GL file.")
    else:
        try:
            import_bank(io.BytesIO(bank_file.getbuffer())).to_csv("data/bank.csv", index=False)
            import_gl(io.BytesIO(gl_file.getbuffer())).to_csv("data/gl_cash.csv", index=False)
        except Exception as e:
            st.error("Sorry, I could not read one of those files. " + str(e))
            st.stop()
        if recurring_file is not None:
            with open("data/recurring.csv", "wb") as f:
                f.write(recurring_file.getbuffer())

        bank = load_bank("data/bank.csv")
        gl = load_gl("data/gl_cash.csv")
        matched, unmatched = match_exact(bank, gl)
        journals = make_journals()
        smart_matched, unmatched_bank, unmatched_gl = smart_match(bank, gl)
        proof = tie_out(bank, gl, unmatched_bank, unmatched_gl)
        statement_date = max(bank["date"].max(), gl["date"].max())
        age = aging(unmatched_bank, unmatched_gl, statement_date)
        why = explain_unmatched(unmatched_bank, unmatched_gl)
        near = find_near_misses(unmatched_bank, unmatched_gl)
        signoff = pd.DataFrame([
            {"item": "Reconciliation run for period ending", "value": str(statement_date.date())},
            {"item": "Bank lines", "value": len(bank)},
            {"item": "GL lines", "value": len(gl)},
            {"item": "Matched lines", "value": len(smart_matched)},
            {"item": "Unmatched lines", "value": len(unmatched_bank) + len(unmatched_gl)},
            {"item": "Unexplained difference (must be 0)", "value": float(proof["amount"].iloc[-1])},
            {"item": "Prepared by", "value": ""},
            {"item": "Reviewed and approved by", "value": ""},
            {"item": "Sign-off date", "value": ""},
        ])
        summary = pd.DataFrame([
            {"item": "Bank lines", "value": len(bank)},
            {"item": "GL lines", "value": len(gl)},
            {"item": "Matched lines", "value": len(matched)},
            {"item": "Unmatched lines", "value": len(unmatched)},
        ])

        buffer = io.BytesIO()
        from src.advisor import advise
        try:
            advisor = advise(unmatched, why)
        except Exception as e:
            advisor = pd.DataFrame([{'item': 'Advisor unavailable', 'suggestion': str(e)[:200], 'confidence': 'Low', 'what_to_check': 'Check the API key and credit, then run again.'}])
        with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
            summary.to_excel(writer, sheet_name="Summary", index=False)
            matched.to_excel(writer, sheet_name="Matched", index=False)
            unmatched.to_excel(writer, sheet_name="Unmatched", index=False)
            journals.to_excel(writer, sheet_name="Draft Journals", index=False)
            proof.to_excel(writer, sheet_name="Tie-Out", index=False)
            age.to_excel(writer, sheet_name="Aging", index=False)
            why.to_excel(writer, sheet_name="Why Unmatched", index=False)
            near.to_excel(writer, sheet_name="Near Misses", index=False)
            signoff.to_excel(writer, sheet_name="Review and Sign-Off", index=False)
            advisor.to_excel(writer, sheet_name="Advisor Suggestions", index=False)

        st.session_state["result"] = {
            "matched": matched, "unmatched": unmatched, "journals": journals,
            "smart": smart_matched, "proof": proof, "age": age,
        "why": why, "near": near,
        "advisor": advisor,
            "excel": buffer.getvalue(),
        }

if "result" in st.session_state:
    r = st.session_state["result"]
    st.success("Done - here are your results.")
    st.write("Matched lines:", len(r["matched"]))
    st.write("Unmatched lines:", len(r["unmatched"]))
    st.subheader("Smart matches (Exact and Likely)")
    st.dataframe(r["smart"])
    st.subheader("Tie-Out proof")
    st.dataframe(r["proof"])
    st.subheader("Unmatched lines")
    st.dataframe(r["unmatched"])
    st.subheader("Aging of unmatched items")
    st.dataframe(r["age"])
    st.subheader("Why these items are unmatched")
    st.dataframe(r["why"])
    if "advisor" in r:
        st.subheader("Advisor suggestions")
        st.dataframe(r["advisor"])
    st.subheader("Possible near misses - check these")
    if len(r["near"]):
        st.dataframe(r["near"])
    else:
        st.write("No near misses found - no two unmatched items look like the same item with a small mistake.")
    st.subheader("Draft journals - please review before posting")
    st.dataframe(r["journals"])
    st.download_button("Download the Excel close pack", data=r["excel"],
                       file_name="close_pack.xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


# --- Part 10: chat assistant (appended to src/app.py) ---
from src.chat import ask_chat

st.divider()
st.subheader("Ask the assistant")
st.caption("Stuck on an error or an unmatched item? Paste it here and ask.")
chat_question = st.chat_input("Ask about an error or an unmatched item...")
if chat_question:
    with st.spinner("Thinking..."):
        st.write(ask_chat(chat_question))


# --- v1.2 power-up 2: AP/AR reconciliation section (appended) ---
# One combined tool: the AP/AR choice only changes the words on
# screen (Vendor/Customer, Bill/Invoice). The engine is the same.
# Results get their own Excel download (3 tabs), separate from
# the month-end close pack.
import io as _apar_io

import pandas as _apar_pd
import streamlit as _apar_st

from src.ap_ar import reconcile_ap_ar as _apar_reconcile

_apar_st.divider()
_apar_st.header("AP/AR Reconciliation")
_apar_st.caption(
    "Upload an invoices/bills file (date, party, invoice_no, amount) "
    "and a payments file (date, party, reference, amount). "
    "The tool reports what is paid, what is still open, and which "
    "payments have no invoice. It never posts anything."
)

_apar_side = _apar_st.radio(
    "Which side are you reconciling?",
    ["Accounts Payable", "Accounts Receivable"],
    horizontal=True,
    key="apar_side",
)
if _apar_side == "Accounts Payable":
    _apar_party_word = "Vendor"
    _apar_doc_word = "Bill"
else:
    _apar_party_word = "Customer"
    _apar_doc_word = "Invoice"

_apar_inv_file = _apar_st.file_uploader(
    _apar_doc_word + "s file (CSV)", type="csv", key="apar_inv_file"
)
_apar_pay_file = _apar_st.file_uploader(
    "Payments file (CSV)", type="csv", key="apar_pay_file"
)

if _apar_st.button("Run AP/AR reconciliation", key="apar_run"):
    if _apar_inv_file is None or _apar_pay_file is None:
        _apar_st.error("Please upload both files first.")
    else:
        try:
            _apar_inv = _apar_pd.read_csv(_apar_inv_file)
            _apar_pay = _apar_pd.read_csv(_apar_pay_file)
            _apar_inv.columns = [str(c).strip().lower() for c in _apar_inv.columns]
            _apar_pay.columns = [str(c).strip().lower() for c in _apar_pay.columns]
            _apar_detail, _apar_open, _apar_unmatched = _apar_reconcile(
                _apar_inv, _apar_pay
            )
            _apar_buf = _apar_io.BytesIO()
            with _apar_pd.ExcelWriter(_apar_buf, engine="openpyxl") as _w:
                _apar_detail.to_excel(_w, sheet_name="All Invoices", index=False)
                _apar_open.to_excel(_w, sheet_name="Open Items", index=False)
                _apar_unmatched.to_excel(
                    _w, sheet_name="Unmatched Payments", index=False
                )
            _apar_st.session_state["apar_result"] = {
                "detail": _apar_detail,
                "open": _apar_open,
                "unmatched": _apar_unmatched,
                "xlsx": _apar_buf.getvalue(),
            }
        except Exception as _apar_exc:
            _apar_st.error("AP/AR run failed: " + str(_apar_exc))

if "apar_result" in _apar_st.session_state:
    _apar_r = _apar_st.session_state["apar_result"]
    _apar_d = _apar_r["detail"]
    _apar_o = _apar_r["open"]
    _apar_u = _apar_r["unmatched"]
    _apar_c1, _apar_c2, _apar_c3, _apar_c4 = _apar_st.columns(4)
    _apar_c1.metric(_apar_doc_word + "s", len(_apar_d))
    _apar_c2.metric(
        "Total amount",
        round(float(_apar_d["invoice_amount"].sum()), 2),
    )
    _apar_c3.metric(
        "Still open", round(float(_apar_o["remaining"].sum()), 2) if len(_apar_o) else 0.0
    )
    _apar_c4.metric("Payments with no " + _apar_doc_word.lower(), len(_apar_u))
    _apar_st.subheader("All " + _apar_doc_word.lower() + "s — paid, partial, unpaid")
    _apar_st.dataframe(_apar_d)
    _apar_st.subheader("Open items — who still owes / is still owed")
    _apar_st.dataframe(_apar_o)
    _apar_st.subheader("Payments with no " + _apar_doc_word.lower())
    _apar_st.dataframe(_apar_u)
    _apar_st.download_button(
        "Download AP/AR reconciliation (Excel)",
        data=_apar_r["xlsx"],
        file_name="ap_ar_reconciliation.xlsx",
        key="apar_download",
    )


# --- v1.2 power-up 3: PDF bank statement import (appended) ---
# Upload a statement PDF; the extractor pulls the transactions
# out as date / description / amount. Preview them here, then
# download bank_from_pdf.csv and upload it in the Bank file box
# above to reconcile. Nothing is posted or changed.
import streamlit as _pdf_st

from src.pdf_import import extract_bank_pdf as _pdf_extract

_pdf_st.divider()
_pdf_st.header("Import a PDF bank statement")
_pdf_st.caption(
    "Upload a bank statement PDF and the tool reads the transactions "
    "out of it (date, description, amount — money in positive, money "
    "out negative). Download them as a CSV, then upload that CSV in "
    "the Bank file box at the top to reconcile."
)

_pdf_file = _pdf_st.file_uploader(
    "Bank statement (PDF)", type="pdf", key="pdf_stmt_file"
)

if _pdf_file is not None:
    _pdf_id = _pdf_file.name + ":" + str(_pdf_file.size)
    _pdf_cached = _pdf_st.session_state.get("pdf_result")
    if not _pdf_cached or _pdf_cached["id"] != _pdf_id:
        try:
            _pdf_frame = _pdf_extract(_pdf_file.getvalue())
            _pdf_st.session_state["pdf_result"] = {
                "id": _pdf_id,
                "frame": _pdf_frame,
                "csv": _pdf_frame.to_csv(index=False).encode("utf-8"),
            }
        except Exception as _pdf_exc:
            _pdf_st.session_state["pdf_result"] = {
                "id": _pdf_id, "frame": None, "csv": None,
            }
            _pdf_st.error("Could not read this PDF: " + str(_pdf_exc))
    _pdf_r = _pdf_st.session_state.get("pdf_result") or {}
    _pdf_f = _pdf_r.get("frame")
    if _pdf_f is not None:
        if len(_pdf_f) == 0:
            _pdf_st.warning(
                "No transactions could be read from this PDF. It may be "
                "a scanned image rather than a text statement, or use a "
                "layout this tool does not know yet."
            )
        else:
            _pdf_in = float(_pdf_f.loc[_pdf_f["amount"] > 0, "amount"].sum())
            _pdf_out = float(-_pdf_f.loc[_pdf_f["amount"] < 0, "amount"].sum())
            _pdf_c1, _pdf_c2, _pdf_c3, _pdf_c4 = _pdf_st.columns(4)
            _pdf_c1.metric("Transactions", len(_pdf_f))
            _pdf_c2.metric("Money in", round(_pdf_in, 2))
            _pdf_c3.metric("Money out", round(_pdf_out, 2))
            _pdf_c4.metric("Net", round(_pdf_in - _pdf_out, 2))
            _pdf_st.dataframe(_pdf_f)
            _pdf_st.download_button(
                "Download as bank.csv",
                data=_pdf_r["csv"],
                file_name="bank_from_pdf.csv",
                key="pdf_download",
            )




# --- Learn recurring tasks (v1.3: approve flow) ---
# Upload several months of bank transactions (CSV with date,
# description, amount). The learner finds items that repeat
# month after month and suggests them as recurring tasks.
# The accountant ticks the ones they want, fills in the
# debit and credit accounts, and presses Approve - only
# then are items written into the recurring list
# (data/recurring.csv), and the next Run drafts their
# journals. Nothing is added or posted automatically.
import io as _learn_io

import pandas as _learn_pd
import streamlit as _learn_st

from src.learn_recurring import append_to_recurring as _learn_append
from src.learn_recurring import build_recurring_rows as _learn_build
from src.learn_recurring import learn_recurring as _learn_run

_learn_st.divider()
_learn_st.header("Learn recurring tasks")
_learn_st.caption(
    "Upload a bank history CSV (date, description, amount) covering "
    "several months. The tool finds items that repeat month after "
    "month - rent, bank charges, subscriptions, payroll - and "
    "suggests them as recurring tasks. You review the suggestions "
    "and decide which ones to add; nothing is added automatically."
)

_learn_file = _learn_st.file_uploader(
    "Bank history (CSV)", type="csv", key="learn_file"
)

if _learn_file is not None:
    _learn_id = _learn_file.name + ":" + str(_learn_file.size)
    _learn_cached = _learn_st.session_state.get("learn_result")
    if not _learn_cached or _learn_cached["id"] != _learn_id:
        try:
            _learn_bank = _learn_pd.read_csv(
                _learn_io.BytesIO(_learn_file.getvalue())
            )
            _learn_found = _learn_run(_learn_bank)
            _learn_st.session_state["learn_result"] = {
                "id": _learn_id,
                "scanned": len(_learn_bank),
                "frame": _learn_found,
                "csv": _learn_found.to_csv(index=False).encode("utf-8"),
            }
        except Exception as _learn_exc:
            _learn_st.session_state["learn_result"] = {
                "id": _learn_id, "scanned": 0, "frame": None,
                "csv": None,
            }
            _learn_st.error(
                "Could not read this CSV: " + str(_learn_exc)
            )
    _learn_r = _learn_st.session_state.get("learn_result") or {}
    _learn_f = _learn_r.get("frame")
    if _learn_f is not None:
        if len(_learn_f) == 0:
            _learn_st.info(
                "No repeating items found. An item has to appear in "
                "at least 2 different months to count as recurring - "
                "try uploading more months of history."
            )
        else:
            _learn_high = int(
                (_learn_f["confidence"] == "High").sum()
            )
            _learn_c1, _learn_c2, _learn_c3 = _learn_st.columns(3)
            _learn_c1.metric("Transactions scanned",
                             _learn_r["scanned"])
            _learn_c2.metric("Recurring items found", len(_learn_f))
            _learn_c3.metric("High confidence", _learn_high)
            _learn_st.dataframe(_learn_f)
            _learn_st.download_button(
                "Download suggestions (CSV)",
                data=_learn_r["csv"],
                file_name="suggested_recurring.csv",
                key="learn_download",
            )
            _learn_st.subheader(
                "Approve items into your recurring list"
            )
            _learn_st.caption(
                "Tick the items you want to add, fill in the debit "
                "and credit accounts for each one, then press "
                "Approve. Approved items are written into your "
                "recurring list (data/recurring.csv), and the next "
                "Run drafts their journals into the close pack."
            )
            _learn_picks = []
            for _learn_i, _learn_row in _learn_f.iterrows():
                _learn_amt = abs(float(_learn_row["avg_amount"]))
                _learn_label = (
                    str(_learn_row["item"]) + " - "
                    + format(_learn_amt, ",.2f") + " per month ("
                    + str(_learn_row["confidence"]) + " confidence)"
                )
                _learn_pick = _learn_st.checkbox(
                    _learn_label, key="learn_pick_" + str(_learn_i)
                )
                if _learn_pick:
                    _learn_a1, _learn_a2, _learn_a3 = (
                        _learn_st.columns(3)
                    )
                    _learn_amount = _learn_a1.number_input(
                        "Monthly amount",
                        min_value=0.0,
                        value=float(_learn_amt),
                        step=0.01,
                        key="learn_amt_" + str(_learn_i),
                    )
                    if float(_learn_row["avg_amount"]) < 0:
                        _learn_dr_default = ""
                        _learn_cr_default = "Cash"
                    else:
                        _learn_dr_default = "Cash"
                        _learn_cr_default = ""
                    _learn_dr = _learn_a2.text_input(
                        "Debit account",
                        value=_learn_dr_default,
                        placeholder="e.g. Rent Expense",
                        key="learn_dr_" + str(_learn_i),
                    )
                    _learn_cr = _learn_a3.text_input(
                        "Credit account",
                        value=_learn_cr_default,
                        placeholder="e.g. Cash",
                        key="learn_cr_" + str(_learn_i),
                    )
                    _learn_picks.append({
                        "item": str(_learn_row["item"]),
                        "monthly_amount": _learn_amount,
                        "account_debit": _learn_dr,
                        "account_credit": _learn_cr,
                    })
            if _learn_st.button(
                "Approve selected items", key="learn_approve"
            ):
                _learn_missing = [
                    p["item"] for p in _learn_picks
                    if not str(p["account_debit"]).strip()
                    or not str(p["account_credit"]).strip()
                ]
                if not _learn_picks:
                    _learn_st.warning(
                        "Tick at least one item first, "
                        "then approve."
                    )
                elif _learn_missing:
                    _learn_st.error(
                        "These items still need a debit and a "
                        "credit account: "
                        + ", ".join(_learn_missing)
                        + ". Nothing was added."
                    )
                else:
                    _learn_rows = _learn_build(_learn_picks)
                    _learn_added, _learn_skipped = _learn_append(
                        _learn_rows, "data/recurring.csv"
                    )
                    if len(_learn_added):
                        _learn_st.success(
                            "Added " + str(len(_learn_added))
                            + " item(s) to your recurring list: "
                            + ", ".join(
                                _learn_added["item"].astype(str)
                            )
                            + ". Run the reconciliation above "
                            "and their draft journals will be in "
                            "the close pack."
                        )
                    if _learn_skipped:
                        _learn_st.info(
                            "Already in your recurring list, so "
                            "skipped: " + ", ".join(_learn_skipped)
                        )
                    if not len(_learn_added) and not _learn_skipped:
                        _learn_st.warning("Nothing was added.")

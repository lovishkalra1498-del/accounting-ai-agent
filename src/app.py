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

st.title("Accounting AI Agent")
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

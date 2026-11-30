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

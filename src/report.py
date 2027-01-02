import pandas as pd
from src.clean import load_bank, load_gl
from src.match import match_exact
from src.recurring import make_journals
from src.bank_rec import reconcile_bank
from src.reconcile import aging

def make_report(balances=None):
    bank = load_bank("data/bank.csv")
    gl = load_gl("data/gl_cash.csv")
    matched, unmatched = match_exact(bank, gl)
    journals = make_journals()
    summary = pd.DataFrame([
        {"item": "Bank lines", "value": len(bank)},
        {"item": "GL lines", "value": len(gl)},
        {"item": "Matched lines", "value": len(matched)},
        {"item": "Unmatched lines", "value": len(unmatched)},
    ])
    rec = reconcile_bank(bank, gl, **(balances or {}))
    unmatched_bank, unmatched_gl = rec["unmatched_bank"], rec["unmatched_gl"]
    proof = rec["proof"]
    statement_date = max(bank["date"].max(), gl["date"].max())
    age = aging(unmatched_bank, unmatched_gl, statement_date)
    with pd.ExcelWriter("output/close_pack.xlsx", engine="openpyxl") as writer:
        summary.to_excel(writer, sheet_name="Summary", index=False)
        matched.to_excel(writer, sheet_name="Matched", index=False)
        unmatched.to_excel(writer, sheet_name="Unmatched", index=False)
        journals.to_excel(writer, sheet_name="Draft Journals", index=False)
        proof.to_excel(writer, sheet_name="Tie-Out", index=False)
        rec["checks"].to_excel(writer, sheet_name="Rec Status", index=False)
        age.to_excel(writer, sheet_name="Aging", index=False)
    print("Saved: output/close_pack.xlsx")

if __name__ == "__main__":
    make_report()

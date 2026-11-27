import pandas as pd
from src.clean import load_bank, load_gl
from src.smart_match import smart_match

def tie_out(bank, gl, unmatched_bank, unmatched_gl):
    bank_total = round(bank["amount"].sum(), 2)
    gl_total = round(gl["amount"].sum(), 2)
    diff = round(bank_total - gl_total, 2)
    ub = round(unmatched_bank["amount"].sum(), 2)
    ug = round(unmatched_gl["amount"].sum(), 2)
    explained = round(ub - ug, 2)
    rows = [
        {"item": "Total per bank file", "amount": bank_total},
        {"item": "Total per GL file", "amount": gl_total},
        {"item": "Difference (bank - GL)", "amount": diff},
        {"item": "Unmatched bank items total", "amount": ub},
        {"item": "Unmatched GL items total", "amount": ug},
        {"item": "Difference explained by unmatched items", "amount": explained},
        {"item": "Unexplained difference (must be 0)", "amount": round(diff - explained, 2)},
    ]
    return pd.DataFrame(rows)

def aging(unmatched_bank, unmatched_gl, statement_date):
    rows = []
    for side, df in [("BANK", unmatched_bank), ("GL", unmatched_gl)]:
        for _, r in df.iterrows():
            days = (statement_date - r["date"]).days
            if days <= 30:
                bucket = "0-30 days"
            elif days <= 60:
                bucket = "31-60 days"
            else:
                bucket = "Over 60 days"
            rows.append({
                "side": side, "date": r["date"], "description": r["description"],
                "amount": r["amount"], "days_outstanding": days, "aging_bucket": bucket,
            })
    return pd.DataFrame(rows)

def run_reconcile():
    bank = load_bank("data/bank.csv")
    gl = load_gl("data/gl_cash.csv")
    matched, unmatched_bank, unmatched_gl = smart_match(bank, gl)
    statement_date = max(bank["date"].max(), gl["date"].max())
    print("Statement date used:", statement_date.date())
    print()
    proof = tie_out(bank, gl, unmatched_bank, unmatched_gl)
    print(proof.to_string(index=False))
    unexplained = proof.loc[proof["item"] == "Unexplained difference (must be 0)", "amount"].iloc[0]
    print()
    if unexplained == 0:
        print("RESULT: TIES OUT - every cent of the difference is explained by the unmatched items.")
    else:
        print("WARNING: unexplained difference of", unexplained, "- something is missing. Check the files.")
    print()
    print("Aging of unmatched items:")
    print(aging(unmatched_bank, unmatched_gl, statement_date).to_string(index=False))
    return proof

if __name__ == "__main__":
    run_reconcile()

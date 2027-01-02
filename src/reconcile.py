import pandas as pd
from src.clean import load_bank, load_gl
from src.bank_rec import reconcile_bank

def tie_out(bank, gl, unmatched_bank=None, unmatched_gl=None, **balances):
    """Tie-out proof, last row = unexplained difference.

    Without the statement and GL ending balances that row is NaN
    (not verified), never 0. See src/bank_rec.py."""
    return reconcile_bank(bank, gl, **balances)["proof"]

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

def run_reconcile(**balances):
    """Sample files. Pass statement_ending, gl_ending and
    statement_date to verify them."""
    rec = reconcile_bank(load_bank("data/bank.csv"),
                         load_gl("data/gl_cash.csv"), **balances)
    print(rec["proof"].to_string(index=False))
    print()
    print("RESULT:", rec["status"], "-", rec["message"])
    return rec["proof"]

if __name__ == "__main__":
    run_reconcile()

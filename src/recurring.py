import pandas as pd

def make_journals(path="data/recurring.csv"):
    df = pd.read_csv(path)
    rows = []
    for _, r in df.iterrows():
        rows.append({
            "item": r["item"],
            "debit_account": r["account_debit"],
            "credit_account": r["account_credit"],
            "amount": round(float(r["monthly_amount"]), 2),
            "note": "Draft - please review before posting",
        })
    return pd.DataFrame(rows)

if __name__ == "__main__":
    print(make_journals())

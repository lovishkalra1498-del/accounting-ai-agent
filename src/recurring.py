import pandas as pd

def _usable_account(value):
    """True only for a present, non-blank account name."""
    if value is None:
        return False
    try:
        if pd.isna(value):
            return False
    except (TypeError, ValueError):
        pass
    return str(value).strip() != ""


def make_journals(path="data/recurring.csv"):
    """Draft journals from a recurring list (path or buffer).
    None = no list, so no journals. Skipped item names travel on
    the result as .attrs["skipped"], private to this call."""
    columns = ["item", "debit_account", "credit_account",
               "amount", "note"]
    skipped = []
    df = pd.DataFrame() if path is None else pd.read_csv(path)
    has_debit = "account_debit" in df.columns
    has_credit = "account_credit" in df.columns
    rows = []
    for _, r in df.iterrows():
        debit = r["account_debit"] if has_debit else None
        credit = r["account_credit"] if has_credit else None
        if not _usable_account(debit) or not _usable_account(credit):
            skipped.append(str(r.get("item", "(unnamed row)")))
            continue
        try:
            amount = round(float(r["monthly_amount"]), 2)
        except (KeyError, TypeError, ValueError):
            skipped.append(str(r.get("item", "(unnamed row)")))
            continue
        rows.append({
            "item": r["item"],
            "debit_account": debit,
            "credit_account": credit,
            "amount": amount,
            "note": "Draft - please review before posting",
        })
    out = pd.DataFrame(rows, columns=columns)
    out.attrs["skipped"] = skipped
    return out

if __name__ == "__main__":
    print(make_journals())

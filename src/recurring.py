import pandas as pd

# --- v2.6 hardening: one bad recurring row must never crash ---
# the app. LAST_SKIPPED collects the item name of every row
# make_journals() skipped on its most recent run (missing or
# blank debit/credit account, or an amount that is not a
# number). app.py reads it right after calling make_journals()
# and warns the user. It is mutated in place (never rebound),
# so any imported reference stays current. make_journals()
# still returns just a DataFrame, so src/report.py - the other
# caller - is unaffected.
LAST_SKIPPED = []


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
    df = pd.read_csv(path)
    LAST_SKIPPED.clear()
    has_debit = "account_debit" in df.columns
    has_credit = "account_credit" in df.columns
    rows = []
    for _, r in df.iterrows():
        debit = r["account_debit"] if has_debit else None
        credit = r["account_credit"] if has_credit else None
        if not _usable_account(debit) or not _usable_account(credit):
            LAST_SKIPPED.append(str(r.get("item", "(unnamed row)")))
            continue
        try:
            amount = round(float(r["monthly_amount"]), 2)
        except (KeyError, TypeError, ValueError):
            LAST_SKIPPED.append(str(r.get("item", "(unnamed row)")))
            continue
        rows.append({
            "item": r["item"],
            "debit_account": debit,
            "credit_account": credit,
            "amount": amount,
            "note": "Draft - please review before posting",
        })
    return pd.DataFrame(rows)

if __name__ == "__main__":
    print(make_journals())

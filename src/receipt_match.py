# Receipt pairing (v2.0 step 2): score bank lines against ONE
# receipt and rank the likely matches. Pure logic - no Streamlit,
# no file reading, no network - so it is deterministic and unit
# testable.
#
# A receipt total is a positive expense; in the bank table money
# OUT is negative, so a receipt of 27.85 is looked for as a bank
# line of -27.85. Only money-out lines (amount < 0) can pair with
# a receipt.
#
# Scoring (100 points, all deterministic):
#   amount  up to 55 - the exact amount is the strongest signal
#   date    up to 25 - same day best, fading over 10 days; a bank
#           line usually lands on or just after the receipt date
#   name    up to 20 - rapidfuzz similarity between the receipt
#           vendor and the bank line description
#
# Labels:
#   Strong   - exact amount AND within 5 days AND the bank line
#              at least partly names the vendor
#   Possible - total score 40 or more, but not Strong
#   Weak     - everything else that scored anything
#
# Every candidate carries a plain-English reason string. This
# module only SUGGESTS: the accountant picks a line and confirms
# the pairing in the app. AI drafts, the accountant decides -
# nothing here matches, posts or saves anything by itself.
import pandas as pd
from rapidfuzz import fuzz

COLUMNS = ["bank_row", "date", "description", "amount",
           "score", "label", "reason"]

_EXACT = 0.005  # half a cent: amounts equal to the cent


def _receipt_fields(receipt):
    """Accept a dict, a Series, or a one-row DataFrame."""
    if isinstance(receipt, pd.DataFrame):
        if len(receipt) == 0:
            return None
        receipt = receipt.iloc[0]
    try:
        vendor = str(receipt["vendor"]).strip()
        date = pd.to_datetime(str(receipt["date"]).strip(),
                              errors="coerce")
        total = float(receipt["total"])
    except (KeyError, TypeError, ValueError):
        return None
    if pd.isna(date) or pd.isna(total):
        return None
    return vendor, date, total


def _amount_points(diff, total):
    if diff <= _EXACT:
        return 55.0
    if diff <= 0.05:
        return 40.0
    if diff <= max(0.50, 0.02 * total):
        return 25.0
    if diff <= 0.05 * total:
        return 12.0
    return 0.0


def _date_points(days):
    table = {0: 25.0, 1: 21.0, 2: 18.0, 3: 15.0, 4: 12.0, 5: 10.0}
    if days in table:
        return table[days]
    if days <= 10:
        return 5.0
    return 0.0


def _reason(diff, total, expense, days, ratio, vendor):
    if diff <= _EXACT:
        amount_part = "Same amount: $%s left the bank" % f"{total:,.2f}"
    elif diff <= max(0.50, 0.05 * total):
        amount_part = ("Amount is close: bank $%s vs receipt $%s"
                       % (f"{expense:,.2f}", f"{total:,.2f}"))
    else:
        amount_part = ("Different amount: bank $%s vs receipt $%s"
                       % (f"{expense:,.2f}", f"{total:,.2f}"))
    if days == 0:
        date_part = "same date as the receipt"
    elif days == 1:
        date_part = "1 day from the receipt date"
    else:
        date_part = "%d days from the receipt date" % days
    if ratio >= 80:
        name_part = "bank line names the vendor (%s)" % vendor
    elif ratio >= 50:
        name_part = "bank line partly matches the vendor name"
    else:
        name_part = "bank line does not name the vendor"
    return amount_part + "; " + date_part + "; " + name_part + "."


def find_matches(receipt, bank, top_n=5):
    """Rank bank lines as pairing candidates for one receipt.

    receipt: dict / Series / one-row DataFrame with vendor, date,
    total (the receipt_import.py columns). bank: DataFrame with
    date, description, amount (money out negative).

    Returns a DataFrame with COLUMNS, best candidate first:
    bank_row is the 0-based row position in the bank frame as
    given, date is YYYY-MM-DD, amount is the signed bank amount,
    score is 0-100, label is Strong / Possible / Weak, and reason
    explains the score in plain English. An empty DataFrame with
    COLUMNS comes back when nothing usable was supplied or no
    money-out line scored anything.
    """
    empty = pd.DataFrame(columns=COLUMNS)
    fields = _receipt_fields(receipt)
    if fields is None or bank is None or len(bank) == 0:
        return empty
    if not {"date", "description", "amount"}.issubset(bank.columns):
        return empty
    vendor, rdate, total = fields
    work = bank.reset_index(drop=True)
    scored = []
    for pos, line in work.iterrows():
        amount = pd.to_numeric(line["amount"], errors="coerce")
        bdate = pd.to_datetime(line["date"], errors="coerce")
        if pd.isna(amount) or pd.isna(bdate) or amount >= 0:
            continue  # not a usable money-out line
        expense = -float(amount)
        diff = abs(expense - total)
        days = abs((bdate - rdate).days)
        ratio = (fuzz.token_set_ratio(vendor, str(line["description"]))
                 if vendor else 0.0)
        score = (_amount_points(diff, total) + _date_points(days)
                 + ratio * 0.20)
        if score <= 0:
            continue
        if diff <= _EXACT and days <= 5 and ratio >= 50:
            label = "Strong"
        elif score >= 40:
            label = "Possible"
        else:
            label = "Weak"
        scored.append({
            "bank_row": int(pos),
            "date": bdate.strftime("%Y-%m-%d"),
            "description": str(line["description"]).strip(),
            "amount": float(amount),
            "score": round(score, 1),
            "label": label,
            "reason": _reason(diff, total, expense, days, ratio, vendor),
            "_days": days,
            "_diff": diff,
        })
    if not scored:
        return empty
    out = pd.DataFrame(scored)
    out = out.sort_values(
        ["score", "_days", "_diff", "bank_row"],
        ascending=[False, True, True, True],
    ).head(top_n)
    return out[COLUMNS].reset_index(drop=True)

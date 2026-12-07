# Invoice pairing (v2.5 step 2): score bank lines against ONE
# supplier invoice and rank the likely payments. Pure logic -
# no Streamlit, no file reading, no network - so it is
# deterministic and unit testable. Mirrors receipt_match.py
# (v2.0), with invoice-aware date logic and an invoice-number
# signal receipts do not have.
#
# An invoice total is a positive amount owed; in the bank
# table money OUT is negative, so an invoice of 192.60 is
# looked for as a bank line of -192.60. Only money-out lines
# (amount < 0) can be a payment of an invoice.
#
# Scoring (100 points, all deterministic):
#   amount      up to 50 - the exact amount is the strongest
#               single signal
#   inv. number up to 20 - the invoice number printed in the
#               bank line description is near-proof it is the
#               payment for this invoice
#   name        up to 15 - rapidfuzz similarity between the
#               invoice vendor and the bank line description
#   date        up to 15 - unlike a receipt (paid on the day),
#               an invoice is normally paid ON or AFTER its
#               date: full credit fades across 0-30 days
#               after, partial credit to 45 days after, a
#               little credit for paying a few days early,
#               then a steep drop
#
# Labels:
#   Strong   - exact amount AND paid 0-30 days after the
#              invoice date AND (the bank line at least partly
#              names the vendor OR prints the invoice number).
#              Exact amount alone is NOT Strong outside that
#              window - the same date gate as receipt pairing.
#   Possible - total score 40 or more, but not Strong
#   Weak     - everything else that scored anything
#
# Every candidate carries a plain-English reason string. This
# module only SUGGESTS: the accountant picks a line and
# confirms the pairing in the app. AI drafts, the accountant
# decides - nothing here matches, posts or saves anything by
# itself.
import pandas as pd
from rapidfuzz import fuzz

COLUMNS = ["bank_row", "bank_date", "bank_description",
           "bank_amount", "score", "label", "reason"]

_EXACT = 0.005  # half a cent: amounts equal to the cent


def _invoice_fields(invoice):
    """Accept a dict, a Series, or a one-row DataFrame."""
    if isinstance(invoice, pd.DataFrame):
        if len(invoice) == 0:
            return None
        invoice = invoice.iloc[0]
    try:
        vendor = str(invoice["vendor"]).strip()
        date = pd.to_datetime(str(invoice["date"]).strip(),
                              errors="coerce")
        total = float(invoice["total"])
    except (KeyError, TypeError, ValueError):
        return None
    if pd.isna(date) or pd.isna(total):
        return None
    inv_no = ""
    try:
        raw_no = invoice["invoice_no"]
    except (KeyError, TypeError):
        raw_no = None
    if raw_no is not None and not pd.isna(raw_no):
        inv_no = str(raw_no).strip()
    return vendor, inv_no, date, total


def _amount_points(diff, total):
    if diff <= _EXACT:
        return 50.0
    if diff <= 0.05:
        return 36.0
    if diff <= max(0.50, 0.02 * total):
        return 22.0
    if diff <= 0.05 * total:
        return 10.0
    return 0.0


def _date_points(delta):
    """delta = bank date minus invoice date, in days."""
    if delta < 0:
        if delta >= -7:
            return 6.0   # paid a few days early: plausible
        if delta >= -30:
            return 2.0
        return 0.0
    if delta == 0:
        return 15.0
    if delta <= 7:
        return 14.0
    if delta <= 14:
        return 12.0
    if delta <= 30:
        return 10.0
    if delta <= 45:
        return 5.0
    return 0.0


def _number_hit(inv_no, description):
    if not inv_no:
        return False
    return inv_no.upper() in str(description).upper()


def _reason(diff, total, expense, delta, ratio, vendor,
            inv_no, hit):
    if diff <= _EXACT:
        amount_part = "Same amount: $%s left the bank" % f"{total:,.2f}"
    elif diff <= max(0.50, 0.05 * total):
        amount_part = ("Amount is close: bank $%s vs invoice $%s"
                       % (f"{expense:,.2f}", f"{total:,.2f}"))
    else:
        amount_part = ("Different amount: bank $%s vs invoice $%s"
                       % (f"{expense:,.2f}", f"{total:,.2f}"))
    if delta == 0:
        date_part = "paid on the invoice date"
    elif delta == 1:
        date_part = "paid 1 day after the invoice date"
    elif delta > 1:
        date_part = "paid %d days after the invoice date" % delta
    elif delta == -1:
        date_part = "paid 1 day before the invoice date"
    else:
        date_part = ("paid %d days before the invoice date"
                     % abs(delta))
    if ratio >= 80:
        name_part = "bank line names the vendor (%s)" % vendor
    elif ratio >= 50:
        name_part = "bank line partly matches the vendor name"
    else:
        name_part = "bank line does not name the vendor"
    parts = [amount_part, date_part, name_part]
    if inv_no:
        if hit:
            parts.append(
                "invoice number %s appears in the bank line"
                % inv_no)
        else:
            parts.append(
                "invoice number does not appear in the bank line")
    return "; ".join(parts) + "."


def find_matches(invoice, bank, top_n=5):
    """Rank bank lines as payment candidates for one invoice.

    invoice: dict / Series / one-row DataFrame with vendor,
    invoice_no, date, total (the invoice_import.py columns).
    bank: DataFrame with date, description, amount (money out
    negative).

    Returns a DataFrame with COLUMNS, best candidate first:
    bank_row is the 0-based row position in the bank frame as
    given, bank_date is YYYY-MM-DD, bank_amount is the signed
    bank amount, score is 0-100, label is Strong / Possible /
    Weak, and reason explains the score in plain English. An
    empty DataFrame with COLUMNS comes back when nothing
    usable was supplied or no money-out line scored anything.
    """
    empty = pd.DataFrame(columns=COLUMNS)
    fields = _invoice_fields(invoice)
    if fields is None or bank is None or len(bank) == 0:
        return empty
    if not {"date", "description", "amount"}.issubset(bank.columns):
        return empty
    vendor, inv_no, idate, total = fields
    work = bank.reset_index(drop=True)
    scored = []
    for pos, line in work.iterrows():
        amount = pd.to_numeric(line["amount"], errors="coerce")
        bdate = pd.to_datetime(line["date"], errors="coerce")
        if pd.isna(amount) or pd.isna(bdate) or amount >= 0:
            continue  # not a usable money-out line
        expense = -float(amount)
        diff = abs(expense - total)
        delta = (bdate - idate).days
        ratio = (fuzz.token_set_ratio(vendor, str(line["description"]))
                 if vendor else 0.0)
        hit = _number_hit(inv_no, line["description"])
        score = (_amount_points(diff, total)
                 + (20.0 if hit else 0.0)
                 + ratio * 0.15
                 + _date_points(delta))
        if score <= 0:
            continue
        if diff <= _EXACT and 0 <= delta <= 30 \
                and (ratio >= 50 or hit):
            label = "Strong"
        elif score >= 40:
            label = "Possible"
        else:
            label = "Weak"
        scored.append({
            "bank_row": int(pos),
            "bank_date": bdate.strftime("%Y-%m-%d"),
            "bank_description": str(line["description"]).strip(),
            "bank_amount": float(amount),
            "score": round(score, 1),
            "label": label,
            "reason": _reason(diff, total, expense, delta, ratio,
                              vendor, inv_no, hit),
            "_delta": abs(delta),
            "_diff": diff,
        })
    if not scored:
        return empty
    out = pd.DataFrame(scored)
    out = out.sort_values(
        ["score", "_delta", "_diff", "bank_row"],
        ascending=[False, True, True, True],
    ).head(top_n)
    return out[COLUMNS].reset_index(drop=True)

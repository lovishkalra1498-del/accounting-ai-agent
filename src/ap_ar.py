# v1.2 power-up 2 of 4: AP/AR reconciliation — src/ap_ar.py
# Matches invoices/bills against payments and reports what is
# paid, what is still open (with aging), and which payments have
# no invoice. Works for AP (vendor bills vs payments made) and
# AR (customer invoices vs receipts) — the files decide.
#
# Inputs (DataFrames):
#   invoices: date, party, invoice_no, amount
#   payments: date, party, reference, amount
#     (reference is the invoice number the payment claims to pay;
#      it may be blank or a payment id like PAY-2211)
#
# Matching:
#   Pass 1 — exact invoice number (reference == invoice_no).
#   Pass 2 — same amount within 10 days + party names alike
#            (rapidfuzz token_set_ratio >= 85).
# Nothing is posted or changed — this only reports.
# Proof test: PYTHONPATH=. python tests/apar_proof.py

import pandas as pd
from rapidfuzz import fuzz


def _norm_text(value):
    """Upper-case text; a blank cell (NaN) is "", never "NAN"."""
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return ""
    text = " ".join(str(value).strip().upper().split())
    return "" if text == "NAN" else text


def _norm_no(value):
    text = _norm_text(value)
    # A number column with a blank in it is read as decimals:
    # 1001.0 is invoice 1001.
    if text.endswith(".0") and text[:-2].isdigit():
        text = text[:-2]
    return text.replace(" ", "").replace("-", "")


def _party_score(a, b):
    a, b = _norm_text(a), _norm_text(b)
    return fuzz.token_set_ratio(a, b) if a and b else 0


def _bucket(days):
    if days <= 30:
        return "0-30 days"
    if days <= 60:
        return "31-60 days"
    if days <= 90:
        return "61-90 days"
    return "90+ days"


def reconcile_ap_ar(invoices, payments):
    """Return (detail, open_items, unmatched_payments) DataFrames.

    detail: one row per invoice — invoice_amount, paid_amount,
    remaining, status (Paid in full / Partially paid / Unpaid /
    Overpaid).
    open_items: invoices with money still owed, with days_open
    and an aging bucket (as of the latest date in the data).
    unmatched_payments: payments no invoice claims.
    """
    inv = invoices.copy()
    pay = payments.copy()
    inv["date"] = pd.to_datetime(inv["date"])
    pay["date"] = pd.to_datetime(pay["date"])
    inv["amount"] = pd.to_numeric(inv["amount"], errors="coerce").fillna(0.0)
    pay["amount"] = pd.to_numeric(pay["amount"], errors="coerce").fillna(0.0)
    inv["no_n"] = inv["invoice_no"].map(_norm_no)
    pay["ref_n"] = pay["reference"].map(_norm_no)

    pairs = []  # (invoice index, payment index, how)
    used_pay = set()

    paid_by_inv = {}

    def _pair(iidx, pidx, how):
        pairs.append((iidx, pidx, how))
        used_pay.add(pidx)
        paid_by_inv[iidx] = (paid_by_inv.get(iidx, 0.0)
                             + float(pay.at[pidx, "amount"]))

    def _is_open(iidx):
        return (float(inv.at[iidx, "amount"])
                - paid_by_inv.get(iidx, 0.0)) > 0.005

    # Pass 1: exact invoice number. Two vendors can use the same
    # number, so when it appears more than once the party name
    # decides, then the invoice that still has money owed.
    inv_by_no = {}
    for iidx, irow in inv.iterrows():
        if irow["no_n"]:
            inv_by_no.setdefault(irow["no_n"], []).append(iidx)
    for pidx, prow in pay.iterrows():
        ref = prow["ref_n"]
        if ref and ref in inv_by_no:
            found = max(inv_by_no[ref], key=lambda i: (
                _party_score(inv.at[i, "party"], prow["party"]),
                _is_open(i)))
            _pair(found, pidx, "Invoice number")

    # Pass 2: party + amount, within 10 days.
    for pidx, prow in pay.iterrows():
        if pidx in used_pay:
            continue
        best_idx, best_rank = None, None
        for iidx, irow in inv.iterrows():
            if abs(float(irow["amount"]) - float(prow["amount"])) > 0.005:
                continue
            if abs((irow["date"] - prow["date"]).days) > 10:
                continue
            score = _party_score(irow["party"], prow["party"])
            # An invoice that still has money owed comes first, so
            # two equal payments clear two equal invoices.
            rank = (_is_open(iidx), score)
            if score >= 85 and (best_rank is None or rank > best_rank):
                best_idx, best_rank = iidx, rank
        if best_idx is not None:
            _pair(best_idx, pidx, "Party + amount")

    rows = []
    for iidx, irow in inv.iterrows():
        amount = round(float(irow["amount"]), 2)
        paid = round(paid_by_inv.get(iidx, 0.0), 2)
        remaining = round(amount - paid, 2)
        if abs(remaining) < 0.005:
            status = "Paid in full"
        elif remaining < 0:
            status = "Overpaid"
        elif paid > 0:
            status = "Partially paid"
        else:
            status = "Unpaid"
        rows.append({
            "date": irow["date"], "party": irow["party"],
            "invoice_no": irow["invoice_no"], "invoice_amount": amount,
            "paid_amount": paid, "remaining": remaining, "status": status,
        })
    detail = pd.DataFrame(rows, columns=[
        "date", "party", "invoice_no", "invoice_amount",
        "paid_amount", "remaining", "status"])

    asof = max(inv["date"].max(), pay["date"].max())
    open_items = detail[detail["remaining"] > 0.005].copy()
    if len(open_items) > 0:
        open_items["days_open"] = (asof - open_items["date"]).dt.days
        open_items["aging"] = open_items["days_open"].map(_bucket)

    unmatched = pay[~pay.index.isin(used_pay)].copy()
    unmatched_payments = unmatched[["date", "party", "reference", "amount"]]
    return detail, open_items, unmatched_payments

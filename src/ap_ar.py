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
    return " ".join(str(value or "").strip().upper().split())


def _norm_no(value):
    return _norm_text(value).replace(" ", "").replace("-", "")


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

    # Pass 1: exact invoice number.
    inv_by_no = {}
    for iidx, irow in inv.iterrows():
        if irow["no_n"]:
            inv_by_no[irow["no_n"]] = iidx
    for pidx, prow in pay.iterrows():
        ref = prow["ref_n"]
        if ref and ref in inv_by_no:
            pairs.append((inv_by_no[ref], pidx, "Invoice number"))
            used_pay.add(pidx)

    # Pass 2: party + amount, within 10 days.
    for pidx, prow in pay.iterrows():
        if pidx in used_pay:
            continue
        best_idx, best_score = None, 0
        for iidx, irow in inv.iterrows():
            if abs(float(irow["amount"]) - float(prow["amount"])) > 0.005:
                continue
            if abs((irow["date"] - prow["date"]).days) > 10:
                continue
            score = fuzz.token_set_ratio(_norm_text(irow["party"]),
                                         _norm_text(prow["party"]))
            if score >= 85 and score > best_score:
                best_idx, best_score = iidx, score
        if best_idx is not None:
            pairs.append((best_idx, pidx, "Party + amount"))
            used_pay.add(pidx)

    paid_by_inv = {}
    for iidx, pidx, _how in pairs:
        paid_by_inv[iidx] = paid_by_inv.get(iidx, 0.0) + float(pay.at[pidx, "amount"])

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
    detail = pd.DataFrame(rows)

    asof = max(inv["date"].max(), pay["date"].max())
    open_items = detail[detail["remaining"] > 0.005].copy()
    if len(open_items) > 0:
        open_items["days_open"] = (asof - open_items["date"]).dt.days
        open_items["aging"] = open_items["days_open"].map(_bucket)

    unmatched = pay[~pay.index.isin(used_pay)].copy()
    unmatched_payments = unmatched[["date", "party", "reference", "amount"]]
    return detail, open_items, unmatched_payments

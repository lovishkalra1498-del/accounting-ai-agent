"""Duplicate-payment warnings for Accounts Payable.

Pure-python checks over a list of bill / payment records. Each record is a
dict with keys:
    vendor     - vendor name (str)
    amount     - bill amount (number or str)
    date       - bill / payment date (date, datetime, or str)
    invoice_no - invoice number (optional)
    ref        - label for messages, e.g. "Bill #12" (optional)

Rules (Reviewer Agent plan, step 1):
    1. Same invoice number used twice for the same vendor -> STRONG.
    2. Same vendor + same amount + same day               -> WARNING.
    3. Same vendor + same amount within 7 days            -> WARNING.
Two genuine same-amount payments a month apart are NOT flagged.

Returns a list of warning dicts: {level, rule, message, rows}.
This module only flags. It never deletes, blocks, or changes anything.
"""

from datetime import date, datetime

WINDOW_DAYS = 7


def _parse_date(value):
    if value is None or value != value:  # NaN / NaT
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d-%m-%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    return None


def _amount(value):
    try:
        amount = round(float(str(value).replace("$", "").replace(",", "").strip()), 2)
    except (TypeError, ValueError):
        return None
    return amount if amount == amount else None  # NaN -> None


def _text(value):
    """Stripped text; a blank spreadsheet cell (NaN) is ""."""
    if value is None or value != value:
        return ""
    text = str(value).strip()
    return "" if text.lower() in ("nan", "nat", "none") else text


def _invoice_text(value):
    """Invoice number as text. A number column with a blank in it
    is read as decimals, so 1001.0 means invoice 1001."""
    text = _text(value)
    if text.endswith(".0") and text[:-2].isdigit():
        text = text[:-2]
    return text


def _vendor_key(value):
    return " ".join(_text(value).lower().split())


def find_duplicate_warnings(records):
    rows = []
    for i, r in enumerate(records):
        rows.append({
            "idx": i,
            "vendor": _text(r.get("vendor")),
            "vendor_key": _vendor_key(r.get("vendor")),
            "amount": _amount(r.get("amount")),
            "date": _parse_date(r.get("date")),
            "invoice": (_invoice_text(r.get("invoice_no"))
                        or _invoice_text(r.get("invoice"))),
            "ref": str(r.get("ref") or "Row %d" % (i + 1)),
        })

    warnings = []
    flagged_pairs = set()

    # Rule 1 - same invoice number, same vendor (any dates).
    seen_invoice = {}
    for row in rows:
        if not row["invoice"]:
            continue
        key = (row["vendor_key"], row["invoice"].lower())
        if key in seen_invoice:
            other = seen_invoice[key]
            warnings.append({
                "level": "STRONG",
                "rule": "same_invoice",
                "message": (
                    "Invoice %s from %s appears twice (%s and %s). "
                    "The same invoice number should never be paid twice - "
                    "did you pay this bill twice?"
                    % (row["invoice"], row["vendor"] or "this vendor",
                       other["ref"], row["ref"])
                ),
                "rows": [other["idx"], row["idx"]],
            })
            flagged_pairs.add((other["idx"], row["idx"]))
        else:
            seen_invoice[key] = row

    # Rules 2 & 3 - same vendor + same amount, same day or within the window.
    for a in range(len(rows)):
        for b in range(a + 1, len(rows)):
            if (a, b) in flagged_pairs:
                continue
            ra, rb = rows[a], rows[b]
            if not ra["vendor_key"] or ra["vendor_key"] != rb["vendor_key"]:
                continue
            if ra["amount"] is None or ra["amount"] != rb["amount"]:
                continue
            if ra["date"] is None or rb["date"] is None:
                continue
            gap = abs((ra["date"] - rb["date"]).days)
            if gap == 0:
                warnings.append({
                    "level": "WARNING",
                    "rule": "same_day",
                    "message": (
                        "%s was charged $%.2f twice on the same day "
                        "(%s and %s). Possible duplicate payment - please check."
                        % (ra["vendor"], ra["amount"], ra["ref"], rb["ref"])
                    ),
                    "rows": [a, b],
                })
            elif gap <= WINDOW_DAYS:
                warnings.append({
                    "level": "WARNING",
                    "rule": "same_amount_close_dates",
                    "message": (
                        "%s was charged $%.2f twice within %d days "
                        "(%s on %s, %s on %s). Possible duplicate payment - "
                        "please check."
                        % (ra["vendor"], ra["amount"], gap,
                           ra["ref"], ra["date"].isoformat(),
                           rb["ref"], rb["date"].isoformat())
                    ),
                    "rows": [a, b],
                })

    return warnings

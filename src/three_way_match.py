"""Three-way match: invoice vs purchase order vs receipt.

Plain rules, no AI: same input, same verdict. Verdicts are
recommendations. Nothing here pays, posts or approves.

  PAY     every check passed
  HOLD    something needs a person; the reasons say what
  REJECT  same vendor and invoice number already submitted

Rules
- The invoice vendor must be the vendor on the PO.
- Price within 2% of the PO, up or down.
- Quantity is checked for the PO as a whole. Everything
  billed so far, by earlier invoices in the file and in the
  optional history, counts against what was ordered AND
  what was received. An earlier invoice on HOLD still
  counts, because it may yet be paid.
- A blank, unreadable, zero or negative figure is a HOLD.
  It never passes by default.
- Without a history file, duplicates and quantities billed
  in earlier batches cannot be seen. The page says so.
"""
import re

import pandas as pd

PRICE_TOLERANCE_PCT = 2.0
TOTAL_TOLERANCE = 0.02

INVOICE_COLUMNS = ["invoice_id", "invoice_number", "vendor",
                   "invoice_date", "po_number", "item",
                   "qty_billed", "unit_price", "tax_pct",
                   "stated_total"]
PO_COLUMNS = ["po_number", "vendor", "item", "qty_ordered",
              "unit_price"]
RECEIPT_COLUMNS = ["po_number", "item", "qty_received"]

_EPS = 1e-9


def _text(value):
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    return str(value).strip()


def _key(value):
    """Compare names and numbers ignoring case, spaces and
    punctuation: 'INV-2001' = 'inv 2001'."""
    return re.sub(r"[\W_]+", "", _text(value).lower())


def _num(value):
    text = _text(value).replace("$", "").replace(",", "")
    try:
        number = float(text)
    except ValueError:
        return None
    return number if abs(number) < float("inf") else None


def _qty(value):
    return format(value, ",.10g")


def _usd(value):
    return "unreadable" if value is None else "$" + format(
        value, ",.2f")


def missing_columns(frame, needed):
    have = {str(c).strip().lower() for c in frame.columns}
    return [c for c in needed if c not in have]


def _records(frame):
    if frame is None or len(frame) == 0:
        return []
    out = frame.copy()
    out.columns = [str(c).strip().lower() for c in out.columns]
    return out.to_dict("records")


def _group(frame):
    groups = {}
    for row in _records(frame):
        gid = _text(row.get("invoice_id")) or "|".join(
            [_key(row.get("vendor")), _key(row.get("invoice_number"))])
        groups.setdefault(gid, []).append(row)
    return groups


def _billed_lines(lines):
    """{(po, item): {name, qty, prices}} for one invoice."""
    out = {}
    for line in lines:
        key = (_key(line.get("po_number")), _key(line.get("item")))
        entry = out.setdefault(key, {
            "name": _text(line.get("item")), "qty": 0.0, "prices": []})
        entry["qty"] += _num(line.get("qty_billed")) or 0.0
        entry["prices"].append(_num(line.get("unit_price")))
    return out


def run_match(invoices, purchase_orders, receipts, history=None):
    """One result dict per invoice, in file order."""
    po_vendor, po_lines = {}, {}
    for row in _records(purchase_orders):
        po = _key(row.get("po_number"))
        if not po:
            continue
        po_vendor.setdefault(po, []).append(_text(row.get("vendor")))
        line = po_lines.setdefault(
            (po, _key(row.get("item"))),
            {"ordered": 0.0, "prices": [], "bad": False})
        qty, price = _num(row.get("qty_ordered")), _num(
            row.get("unit_price"))
        if qty is None or qty <= 0 or price is None or price <= 0:
            line["bad"] = True
        else:
            line["ordered"] += qty
            line["prices"].append(price)

    received = {}
    for row in _records(receipts):
        key = (_key(row.get("po_number")), _key(row.get("item")))
        qty = _num(row.get("qty_received"))
        line = received.setdefault(key, {"qty": 0.0, "bad": False})
        if qty is None:
            line["bad"] = True
        else:
            line["qty"] += qty          # a return is negative

    seen_number, seen_amount, billed = {}, {}, {}

    def remember(lines, label, count_quantity):
        head = lines[0]
        vendor = _key(head.get("vendor"))
        number = _key(head.get("invoice_number"))
        total = _num(head.get("stated_total"))
        if vendor and number:
            seen_number.setdefault((vendor, number), label)
        if vendor and total is not None:
            seen_amount.setdefault(
                (vendor, round(total, 2),
                 _text(head.get("invoice_date"))), label)
        if count_quantity:
            for key, line in _billed_lines(lines).items():
                if line["qty"]:
                    billed.setdefault(key, []).append(
                        (label, line["qty"]))

    def vendor_on_po(vendor, po):
        return _key(vendor) in {_key(v) for v in po_vendor.get(po, [])}

    for lines in _group(history).values():
        number = _text(lines[0].get("invoice_number")) or "(no number)"
        remember(lines, number + " (history)", True)

    results = []
    for gid, lines in _group(invoices).items():
        head = lines[0]
        vendor = _text(head.get("vendor"))
        number = _text(head.get("invoice_number"))
        date = _text(head.get("invoice_date"))
        po_text = _text(head.get("po_number"))
        po = _key(po_text)
        stated = _num(head.get("stated_total"))
        reasons, details = [], []

        def hold(reason, detail=None):
            reasons.append(reason)
            if (detail or reason) not in details:
                details.append(detail or reason)

        # --- duplicates
        first = (seen_number.get((_key(vendor), _key(number)))
                 if number else None)
        duplicate = first is not None
        if duplicate:
            hold("Duplicate invoice number — this vendor already "
                 "submitted invoice " + first + ".",
                 "Paying both would pay the same bill twice.")
        elif stated is not None:
            twin = seen_amount.get(
                (_key(vendor), round(stated, 2), date))
            if twin is not None:
                hold("Possible duplicate — same vendor, amount and "
                     "date as invoice " + twin + ".",
                     "A different invoice number carries the same "
                     "amount (%s) and date (%s). Confirm these are "
                     "two separate bills." % (_usd(stated), date))

        # --- the invoice itself
        if not number:
            hold("No invoice number — duplicates cannot be checked.")
        for field, label in (("vendor", "vendors"),
                             ("invoice_number", "invoice numbers"),
                             ("po_number", "PO numbers"),
                             ("stated_total", "totals")):
            if len({_key(r.get(field)) for r in lines}) > 1:
                hold("The lines of this invoice show different "
                     + label + ".")
        subtotal, readable = 0.0, stated is not None and stated > 0
        for line in lines:
            qty = _num(line.get("qty_billed"))
            price = _num(line.get("unit_price"))
            tax_text = _text(line.get("tax_pct"))
            tax = 0.0 if not tax_text else _num(tax_text)
            if (qty is None or qty <= 0 or price is None
                    or price <= 0 or tax is None or tax < 0):
                readable = False
            else:
                subtotal += qty * price * (1 + tax / 100)
        computed = round(subtotal, 2) if readable else None
        if not readable:
            hold("A quantity, price, tax or total is blank, "
                 "unreadable, zero or negative.",
                 "Mira will not guess a figure. Correct it, or "
                 "handle it by hand if this is a credit note.")
        elif abs(computed - stated) > TOTAL_TOLERANCE + _EPS:
            hold("Invoice total does not re-add — the lines plus "
                 "tax come to %s, but the invoice states %s."
                 % (_usd(computed), _usd(stated)),
                 "Difference: %s." % _usd(abs(computed - stated)))

        # --- PO, vendor, price, quantity
        right_vendor = False
        if not po or po not in po_vendor:
            hold("No purchase order — " + (
                 "PO " + po_text + " is not in the purchase order "
                 "list." if po else "this invoice names no PO."),
                 "Without a PO, price and quantity cannot be "
                 "checked.")
        else:
            right_vendor = vendor_on_po(vendor, po)
            if not right_vendor:
                hold("Wrong vendor — the invoice is from %s, but %s "
                     "was issued to %s."
                     % (vendor or "(blank)", po_text,
                        ", ".join(sorted(set(po_vendor[po])))
                        or "(blank)"),
                     "Confirm who the vendor is before paying "
                     "anyone.")
            for key, line in _billed_lines(lines).items():
                if key[0] != po:
                    continue            # already held above
                name = line["name"] or "(blank item)"
                on_po = po_lines.get(key)
                if on_po is None:
                    hold("Item not on the PO — '%s' does not appear "
                         "on %s." % (name, po_text))
                    continue
                if on_po["bad"]:
                    hold("The PO line for '%s' has a blank, zero or "
                         "unreadable quantity or price." % name)
                    continue
                for price in line["prices"]:
                    if price is None:
                        continue        # already held above
                    po_price = min(on_po["prices"],
                                   key=lambda p: abs(p - price))
                    gap = (price - po_price) / po_price * 100
                    if abs(gap) > PRICE_TOLERANCE_PCT + _EPS:
                        hold("Price %s the PO — '%s' billed at %s, "
                             "PO price %s (%+.1f%%, outside ±%g%%)."
                             % ("above" if gap > 0 else "below",
                                name, _usd(price), _usd(po_price),
                                gap, PRICE_TOLERANCE_PCT))
                got = received.get(key, {"qty": 0.0, "bad": False})
                if got["bad"]:
                    hold("A goods receipt for '%s' has an unreadable "
                         "quantity." % name)
                    continue
                earlier = [] if duplicate else billed.get(key, [])
                total = line["qty"] + sum(q for _, q in earlier)
                before = ("" if not earlier else
                          " Already billed: " + ", ".join(
                              "%s on %s" % (_qty(q), label)
                              for label, q in earlier) + ".")
                for limit, verb in ((got["qty"], "received"),
                                    (on_po["ordered"], "ordered")):
                    if total > limit + _EPS:
                        hold("Billed for more than was %s — '%s': "
                             "%s billed in total, %s %s."
                             % (verb, name, _qty(total), _qty(limit),
                                verb),
                             "This invoice bills %s.%s"
                             % (_qty(line["qty"]), before))

        verdict = ("REJECT" if duplicate else
                   "HOLD" if reasons else "PAY")
        # A duplicate or a wrong-vendor bill must not use up the
        # real vendor's quantity.
        remember(lines, number or gid,
                 not duplicate and right_vendor)
        results.append({
            "invoice_id": gid, "invoice_number": number or "—",
            "vendor": vendor, "invoice_date": date,
            "po_number": po_text or "—", "stated_total": stated,
            "amount_text": _usd(stated), "computed_total": computed,
            "verdict": verdict, "reasons": reasons,
            "details": details})
    return results

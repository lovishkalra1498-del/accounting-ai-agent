"""Reviewer Agent - rules core (v43, AP/AR added in v44).

The second pair of eyes. The preparer agent does the work
(matches, journals, payroll); this module independently
re-checks the FINISHED work and only FLAGS problems. It
never changes, posts, or approves anything - the human
decides. Plain deterministic rules: free, instant, and it
never hallucinates a number.

Checks in this module:
- Payroll ledger rows: gross - every deduction = net, to
  the cent; Social Security recomputed at 6.2% up to the
  $176,100 wage base (tracked per employee, year to date);
  Medicare recomputed at 1.45% plus the 0.9% additional
  tax on year-to-date wages above $200,000.
- Journal entries: debits = credits, exactly; no line with
  a missing account.
- Pairings (receipt/invoice to bank line): amounts must
  match exactly; a "Weak" match is called out for review.
- AP/AR reconciliation rows: invoice amount - paid must
  equal the remaining balance, to the cent; overpaid
  invoices (paid more than the invoice, or a negative
  remaining balance) are flagged; payments that matched
  no invoice are counted as a note.

Every function returns a list of findings:
    {"level": "problem" | "note", "message": str}
An empty list means the reviewer found nothing to flag.
"""

SS_RATE = 0.062
SS_WAGE_BASE = 176100.0
MEDICARE_RATE = 0.0145
MEDICARE_ADDL_RATE = 0.009
MEDICARE_ADDL_THRESHOLD = 200000.0

_CENT = 0.011  # one cent, with float slack


def _num(value):
    """Best-effort float; None when the value is unusable."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip().replace("$", "").replace(",", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _pick(row, names):
    for name in names:
        if name in row and row.get(name) not in (None, ""):
            return _num(row.get(name))
    return None


def _money(x):
    return "$" + format(round(float(x), 2), ",.2f")


# ------------------------------------------------------------------
# Payroll
# ------------------------------------------------------------------

def review_payroll_ledger(rows):
    """Re-check saved paycheck rows (dicts, e.g. from the
    payroll ledger CSV). Column names are matched flexibly
    (gross / gross_pay, ss / social_security, ...)."""
    findings = []
    ytd_gross = {}  # employee -> gross paid before this row

    for idx, row in enumerate(rows, start=1):
        label = str(row.get("employee") or row.get("name") or "").strip()
        where = "Paycheck %d" % idx + ((" (%s)" % label) if label else "")

        gross = _pick(row, ["gross", "gross_pay", "gross_wages"])
        if gross is None:
            findings.append({
                "level": "problem",
                "message": where + ": gross pay is missing or unreadable - "
                                   "this row cannot be reviewed.",
            })
            continue

        federal = _pick(row, ["federal", "federal_tax", "federal_withholding"]) or 0.0
        ss = _pick(row, ["ss", "social_security", "ss_tax"])
        medicare = _pick(row, ["medicare", "medicare_tax"])
        addl_med = _pick(row, ["additional_medicare"]) or 0.0
        if medicare is not None:
            medicare = medicare + addl_med
        state = _pick(row, ["state", "state_tax", "state_withholding"]) or 0.0
        local = _pick(row, ["local", "local_tax"]) or 0.0
        pa_uc = _pick(row, ["pa_uc", "pa_employee_uc"]) or 0.0
        emp_taxes = _pick(row, ["employee_taxes", "employee_tax_total"]) or 0.0
        net = _pick(row, ["net", "net_pay"])

        # 1. Arithmetic: gross - deductions = net, to the cent.
        if net is not None:
            deductions = (federal + (ss or 0.0) + (medicare or 0.0)
                          + state + local + pa_uc + emp_taxes)
            expected_net = round(gross - deductions, 2)
            if abs(net - expected_net) > _CENT:
                findings.append({
                    "level": "problem",
                    "message": (
                        "%s: gross %s minus deductions %s = %s, but the "
                        "net shown is %s - a difference of %s."
                        % (where, _money(gross), _money(deductions),
                           _money(expected_net), _money(net),
                           _money(abs(net - expected_net)))),
                })

        # 2 + 3. FICA recomputed independently, with YTD caps.
        before = ytd_gross.get(label, 0.0)
        if ss is not None:
            taxable = max(0.0, min(gross, SS_WAGE_BASE - before))
            expected_ss = round(SS_RATE * taxable, 2)
            if abs(ss - expected_ss) > _CENT:
                if before + gross > SS_WAGE_BASE and taxable < gross:
                    why = ("the $176,100 Social Security wage base is "
                           "reached during this check")
                else:
                    why = "6.2% of the taxable wages"
                findings.append({
                    "level": "problem",
                    "message": (
                        "%s: Social Security shown is %s, but %s gives "
                        "%s - please check." % (where, _money(ss), why,
                                                _money(expected_ss))),
                })
        if medicare is not None:
            addl_base = (max(0.0, before + gross - MEDICARE_ADDL_THRESHOLD)
                         - max(0.0, before - MEDICARE_ADDL_THRESHOLD))
            expected_med = round(MEDICARE_RATE * gross
                                 + MEDICARE_ADDL_RATE * addl_base, 2)
            if abs(medicare - expected_med) > _CENT:
                findings.append({
                    "level": "problem",
                    "message": (
                        "%s: Medicare shown is %s, but 1.45%% of gross "
                        "(plus 0.9%% above $200,000 year-to-date) gives "
                        "%s - please check."
                        % (where, _money(medicare), _money(expected_med))),
                })

        ytd_gross[label] = before + gross

    return findings


# ------------------------------------------------------------------
# Journals
# ------------------------------------------------------------------

def review_journals(entries):
    """Re-check journal entries. Each entry is a dict with
    either {"debit": x, "credit": y} totals or "lines":
    [{"account": ..., "debit": ..., "credit": ...}, ...]."""
    findings = []
    for idx, entry in enumerate(entries, start=1):
        label = str(entry.get("ref") or entry.get("id")
                    or ("entry %d" % idx))
        lines = entry.get("lines")
        if lines:
            debit = 0.0
            credit = 0.0
            for line in lines:
                account = str(line.get("account") or "").strip()
                if not account:
                    findings.append({
                        "level": "problem",
                        "message": ("Journal %s: a line has no account - "
                                    "it cannot be posted as-is." % label),
                    })
                debit += _num(line.get("debit")) or 0.0
                credit += _num(line.get("credit")) or 0.0
        else:
            debit = _num(entry.get("debit"))
            credit = _num(entry.get("credit"))
            if debit is None or credit is None:
                findings.append({
                    "level": "problem",
                    "message": ("Journal %s: debit or credit is missing "
                                "or unreadable - this entry cannot be "
                                "reviewed." % label),
                })
                continue
        if abs(debit - credit) > 0.005:
            findings.append({
                "level": "problem",
                "message": (
                    "Journal %s: debit %s, credit %s - does not balance "
                    "(difference %s)."
                    % (label, _money(debit), _money(credit),
                       _money(abs(debit - credit)))),
            })
    return findings


# ------------------------------------------------------------------
# Pairings (receipt / invoice matched to a bank line)
# ------------------------------------------------------------------

def review_pairings(pairs):
    """Re-check matched pairs. Each pair is a dict:
    {"ref": label, "doc_amount": x, "bank_amount": y,
     "strength": "Strong" | "Possible" | "Weak" (optional)}"""
    findings = []
    for idx, pair in enumerate(pairs, start=1):
        label = str(pair.get("ref") or pair.get("label")
                    or ("pair %d" % idx))
        doc = _num(pair.get("doc_amount"))
        bank = _num(pair.get("bank_amount"))
        if doc is None or bank is None:
            findings.append({
                "level": "problem",
                "message": ("%s: an amount is missing or unreadable - "
                            "this match cannot be reviewed." % label),
            })
            continue
        diff = round(abs(doc - bank), 2)
        if diff > 0.005:
            findings.append({
                "level": "problem",
                "message": (
                    "%s matched to a bank line %s off (%s vs %s) - "
                    "likely a forced match, please check."
                    % (label, _money(diff), _money(doc), _money(bank))),
            })
        elif str(pair.get("strength") or "").strip().lower() == "weak":
            findings.append({
                "level": "note",
                "message": ("%s: amounts match, but the match itself "
                            "was rated Weak - worth a second look."
                            % label),
            })
    return findings


def review_apar(detail_rows, unmatched_rows=None):
    """Re-check a finished AP/AR reconciliation.

    detail_rows: one dict per invoice/bill, with flexible
    column names - amount (invoice_amount/amount), paid
    (paid/paid_amount/amount_paid), remaining
    (remaining/balance). unmatched_rows: payments that
    matched no invoice (counted as a note, never a problem).
    """
    def _text(row, names):
        for name in names:
            if name in row and row.get(name) not in (None, ""):
                return str(row.get(name))
        return None

    findings = []
    for i, row in enumerate(detail_rows or [], start=1):
        party = _text(row, ["party", "vendor", "customer", "name"])
        inv = _text(row, ["invoice_no", "invoice", "invoice_number"])
        label = "Row %d" % i
        if party:
            label = str(party)
            if inv:
                label += " " + str(inv)
        amount = _pick(row, ["invoice_amount", "amount", "total"])
        paid = _pick(row, ["paid", "paid_amount", "amount_paid",
                           "total_paid"])
        remaining = _pick(row, ["remaining", "balance", "open_amount"])
        if amount is not None and paid is not None \
                and remaining is not None:
            expected = round(amount - paid, 2)
            if abs(expected - remaining) > 0.005:
                findings.append({
                    "level": "problem",
                    "message": ("%s: %s - %s paid leaves %s, but "
                                "the remaining balance shows %s."
                                % (label, _money(amount),
                                   _money(paid), _money(expected),
                                   _money(remaining))),
                })
        if amount is not None and paid is not None \
                and paid - amount > 0.005:
            findings.append({
                "level": "problem",
                "message": ("%s: paid %s against an invoice of "
                            "%s - overpaid by %s."
                            % (label, _money(paid), _money(amount),
                               _money(paid - amount))),
            })
        elif remaining is not None and remaining < -0.005:
            findings.append({
                "level": "problem",
                "message": ("%s: remaining balance is %s - "
                            "below zero."
                            % (label, _money(remaining))),
            })
    n_unmatched = len(unmatched_rows or [])
    if n_unmatched:
        findings.append({
            "level": "note",
            "message": ("%d payment(s) matched no invoice - "
                        "listed above under 'Payments with no "
                        "bill/invoice'; worth a look, not "
                        "necessarily an error." % n_unmatched),
        })
    return findings


def summarize(findings):
    """(problems, notes) counts for a review-note header."""
    problems = sum(1 for f in findings if f.get("level") == "problem")
    notes = sum(1 for f in findings if f.get("level") == "note")
    return problems, notes

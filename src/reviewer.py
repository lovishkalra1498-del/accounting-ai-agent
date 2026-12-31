"""Reviewer Agent - rules core (v43, AP/AR added in v44,
tie-out and bank statement checks added in v55,
confirmed-bundle check added in v57).

The second pair of eyes. The preparer agent does the work
(matches, journals, payroll); this module independently
re-checks the FINISHED work and only FLAGS problems. It
never changes, posts, or approves anything - the human
decides. Plain deterministic rules: free, instant, and it
never hallucinates a number.

Checks in this module:
- Payroll ledger rows: gross - every deduction = net, to
  the cent; Social Security recomputed at 6.2% up to the
  year's wage base (tracked per employee, year to date);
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
- Tie-out proof (Month-End Close): the unexplained
  difference must be exactly zero, and the proof's own
  arithmetic is re-added independently - bank total
  minus GL total, explained by the unmatched items,
  leaves the unexplained difference.
- Bank statement lines (Bank Reconciliation): a line
  whose amount or date cannot be read is a problem; the
  same line appearing twice (same date, description and
  amount) is flagged as a likely double-read; lines the
  reader marked "unsure" and zero-amount lines are notes.
- Confirmed bundles (Month-End Close, v57): for every
  bundle the accountant confirmed in the Bundle Finder,
  the parts still in transit must re-add to the deposit
  they explain, the parts plus anything that cleared
  separately must re-add to the original bundle total,
  and no receipt may serve in two confirmed bundles.

Every function returns a list of findings:
    {"level": "problem" | "note", "message": str}
An empty list means the reviewer found nothing to flag.
"""

import math
from datetime import datetime

from src.payroll_tables import SOCIAL_SECURITY_WAGE_BASES

SS_RATE = 0.062
MEDICARE_RATE = 0.0145
MEDICARE_ADDL_RATE = 0.009
MEDICARE_ADDL_THRESHOLD = 200000.0

_CENT = 0.011  # one cent, with float slack


def _num(value):
    """Best-effort float; None when the value is unusable."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    text = str(value).strip().replace("$", "").replace(",", "")
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1].strip()
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _pick(row, names):
    """First readable number among the column names. A column
    that holds text is passed over: the payroll ledger's
    "state" is the state code (PA), the tax is "state_tax"."""
    for name in names:
        number = _num(row.get(name))
        if number is not None:
            return number
    return None


def _pay_day(row):
    """The row's pay date, or None when missing/unreadable."""
    text = str(row.get("pay_date") or row.get("date") or "").strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y"):
        try:
            return datetime.strptime(text[:10], fmt)
        except ValueError:
            continue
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
    ytd_gross = {}  # (employee, year) -> gross paid before this row

    # Year-to-date caps depend on the order checks were PAID, which
    # is not always the order they were saved. Rows keep their own
    # number in the messages; undated rows stay last, in file order.
    days = [_pay_day(row) for row in rows]
    order = sorted(range(len(rows)), key=lambda i: (
        days[i] is None, days[i] or datetime.min, i))

    for pos in order:
        idx, row = pos + 1, rows[pos]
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
        state = _pick(row, ["state_tax", "state_withholding", "state"]) or 0.0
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
        year = days[pos].year if days[pos] else None
        before = ytd_gross.get((label, year), 0.0)
        if ss is not None:
            # An undated check is held to the newest base we know.
            wage_base = SOCIAL_SECURITY_WAGE_BASES.get(
                year, max(SOCIAL_SECURITY_WAGE_BASES.values()))
            taxable = max(0.0, min(gross, wage_base - before))
            expected_ss = round(SS_RATE * taxable, 2)
            if abs(ss - expected_ss) > _CENT:
                if before + gross > wage_base and taxable < gross:
                    why = ("the $%s Social Security wage base is "
                           "reached during this check"
                           % format(wage_base, ",.0f"))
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

        ytd_gross[(label, year)] = before + gross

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


# ------------------------------------------------------------------
# Tie-out proof (Month-End Close)
# ------------------------------------------------------------------

def review_tie_out(rows):
    """Re-check the close pack's tie-out proof. Rows are
    dicts with "item" / "amount" (the Tie-Out sheet). The
    unexplained difference must be zero, and the proof's
    own arithmetic is re-added from its parts."""
    def _find(name):
        for row in rows or []:
            if str(row.get("item") or "").strip().lower() == name:
                return _num(row.get("amount"))
        return None

    findings = []
    unexplained = _find("unexplained difference (must be 0)")
    if unexplained is None:
        findings.append({
            "level": "problem",
            "message": ("The tie-out proof has no 'Unexplained "
                        "difference' line, or its amount is "
                        "unreadable - the tie-out cannot be "
                        "verified."),
        })
        return findings
    if abs(unexplained) > 0.005:
        findings.append({
            "level": "problem",
            "message": (
                "Tie-out: the unexplained difference is %s, not "
                "zero - the bank and GL totals do not tie out, "
                "and the unmatched items do not explain %s of "
                "the gap." % (_money(unexplained),
                              _money(abs(unexplained)))),
        })
    bank_total = _find("total per bank file")
    gl_total = _find("total per gl file")
    diff = _find("difference (bank - gl)")
    ub = _find("unmatched bank items total")
    ug = _find("unmatched gl items total")
    explained = _find("difference explained by unmatched items")
    parts = [bank_total, gl_total, diff, ub, ug, explained]
    if all(p is not None for p in parts):
        for label, shown, expect in (
                ("Difference (bank - GL)", diff,
                 round(bank_total - gl_total, 2)),
                ("Difference explained by unmatched items",
                 explained, round(ub - ug, 2)),
                ("Unexplained difference", unexplained,
                 round(diff - explained, 2))):
            if abs(shown - expect) > 0.005:
                findings.append({
                    "level": "problem",
                    "message": (
                        "Tie-out proof: %s shows %s, but its own "
                        "numbers re-add to %s - the proof itself "
                        "does not add up."
                        % (label, _money(shown), _money(expect))),
                })
    return findings


# ------------------------------------------------------------------
# Bank statement lines (Bank Reconciliation)
# ------------------------------------------------------------------

def review_bank_statement(rows):
    """Re-check the reviewed bank statement lines (dicts
    with date / description / amount, and an optional
    confidence of "sure" | "unsure")."""
    findings = []
    groups = {}
    for idx, row in enumerate(rows or [], start=1):
        date = str(row.get("date") or "").strip()
        desc = str(row.get("description") or "").strip()
        label = "Statement line %d" % idx
        if date or desc:
            label += " (%s)" % " ".join(
                p for p in (date, desc) if p)
        amount = _num(row.get("amount"))
        if amount is None:
            findings.append({
                "level": "problem",
                "message": (label + ": the amount is missing or "
                            "unreadable - this line cannot be "
                            "reconciled as-is."),
            })
            continue
        if not date:
            findings.append({
                "level": "problem",
                "message": (label + ": the date is missing - "
                            "this line cannot be placed in a "
                            "period."),
            })
        if amount == 0:
            findings.append({
                "level": "note",
                "message": (label + ": the amount is $0.00 - "
                            "worth confirming against the "
                            "statement."),
            })
        if str(row.get("confidence") or "").strip().lower() \
                == "unsure":
            findings.append({
                "level": "note",
                "message": (label + ": the reader was unsure "
                            "about this line - worth a second "
                            "look against the statement."),
            })
        key = (date, round(amount, 2))
        groups.setdefault(key, []).append(desc)
    for (date, amount), descs in groups.items():
        if len(descs) < 2:
            continue
        where = "%s, %s" % (date or "(no date)", _money(amount))
        if len(set(descs)) == 1:
            findings.append({
                "level": "problem",
                "message": (
                    "Statement lines on %s appear %d times with "
                    "the same description (%s) - if the "
                    "statement shows this line once, one copy "
                    "is a double-read."
                    % (where, len(descs), descs[0] or "(blank)")),
            })
        else:
            findings.append({
                "level": "note",
                "message": (
                    "Statement lines on %s share the same date "
                    "and amount but have different descriptions "
                    "- possibly two real payments, worth a "
                    "look." % where),
            })
    return findings


# ------------------------------------------------------------------
# Confirmed bundles (v57)
# ------------------------------------------------------------------

def review_bundles(bundles):
    """Re-check bundles the accountant confirmed in the
    Bundle Finder (src/bundles.py). Each bundle is a
    suggestion dict: {"kind", "bank", "gl_rows",
    "cleared_rows", "total", "bank_amount", "in_transit"}.

    The confirmation was the accountant's decision; this
    check only re-verifies the arithmetic and the
    bookkeeping hygiene:
    - The parts still in transit re-add to the deposit
      they explain, and the parts plus anything that
      cleared separately re-add to the bundle total.
    - No receipt (same date, description and amount)
      serves in two confirmed bundles, or twice in one -
      one receipt cannot settle two deposits.
    """
    findings = []
    if not bundles:
        return findings

    def _text(row, names):
        for name in names:
            if name in row and row.get(name) not in (None, ""):
                return str(row.get(name)).strip()
        return ""

    def _amount(row):
        return _pick(row, ("amount", "invoice_amount", "total"))

    def _sum(rows):
        total = 0.0
        bad = False
        for row in rows:
            amount = _amount(row)
            if amount is None:
                bad = True
            else:
                total += amount
        return round(total, 2), bad

    seen = {}
    for pos, bundle in enumerate(bundles):
        if not isinstance(bundle, dict):
            continue
        bank = bundle.get("bank") or {}
        bank_amount = _num(bundle.get("bank_amount"))
        if bank_amount is None:
            bank_amount = _amount(bank)
        total = _num(bundle.get("total"))
        in_transit = _num(bundle.get("in_transit"))
        if in_transit is None:
            in_transit = bank_amount
        label = "Confirmed bundle %d (bank deposit %s, %s)" % (
            pos + 1,
            _text(bank, ("date",)) or "(no date)",
            _money(bank_amount) if bank_amount is not None
            else "(no amount)")

        parts = bundle.get("gl_rows") or []
        cleared = bundle.get("cleared_rows") or []
        parts_sum, parts_bad = _sum(parts)
        cleared_sum, cleared_bad = _sum(cleared)
        if parts_bad or cleared_bad:
            findings.append({
                "level": "problem",
                "message": (
                    "%s - one of its parts has no readable "
                    "amount, so the bundle cannot be "
                    "re-verified. Un-confirm it and look at "
                    "the lines again." % label),
            })
        else:
            if (in_transit is not None
                    and abs(parts_sum - in_transit) >= _CENT):
                findings.append({
                    "level": "problem",
                    "message": (
                        "%s - the parts still in transit "
                        "add up to %s, but the deposit they "
                        "explain is %s - a difference of %s. "
                        "The bundle no longer proves "
                        "itself; un-confirm it and look "
                        "again." % (label, _money(parts_sum),
                                    _money(in_transit),
                                    _money(abs(
                                        parts_sum - in_transit)))),
                })
            if (total is not None
                    and abs(parts_sum + cleared_sum - total)
                    >= _CENT):
                findings.append({
                    "level": "problem",
                    "message": (
                        "%s - its parts plus the part that "
                        "cleared separately add up to %s, "
                        "but the bundle total on record is "
                        "%s - a difference of %s. "
                        "Un-confirm it and look again."
                        % (label,
                           _money(parts_sum + cleared_sum),
                           _money(total),
                           _money(abs(parts_sum + cleared_sum
                                      - total)))),
                })

        for row in parts:
            key = (_text(row, ("date",)),
                   _text(row, ("description", "desc", "name",
                               "vendor", "party")),
                   _amount(row))
            seen.setdefault(key, []).append(pos)

    for (bdate, bdesc, bamount), positions in seen.items():
        if len(positions) < 2:
            continue
        where = "%s, %s" % (bdesc or "(no description)",
                            _money(bamount)
                            if bamount is not None else "?")
        if len(set(positions)) == 1:
            findings.append({
                "level": "problem",
                "message": (
                    "Receipt %s (%s) is listed %d times "
                    "inside confirmed bundle %d - a receipt "
                    "cannot be spent twice. Un-confirm the "
                    "bundle and look again."
                    % (where, bdate or "(no date)",
                       len(positions), positions[0] + 1)),
            })
        else:
            findings.append({
                "level": "problem",
                "message": (
                    "Receipt %s (%s) serves in %d "
                    "confirmed bundles (bundles %s) - one "
                    "receipt cannot settle two deposits. "
                    "Un-confirm the wrong one."
                    % (where, bdate or "(no date)",
                       len(set(positions)),
                       " and ".join(str(p + 1)
                                    for p in sorted(
                                        set(positions))))),
            })
    return findings


# ------------------------------------------------------------------
# Credit Card Reconciliation (v59)
# ------------------------------------------------------------------

def review_card_rec(pairs, statement_rows=None, book_rows=None,
                    tie_out=None):
    """Re-check a finished credit card reconciliation.

    pairs: the matcher's pairs - dicts with "statement"
    and "book" row dicts, a "kind" ("charge" or
    "payment"), and "statement_index" / "book_index"
    positions. statement_rows / book_rows: the full
    input lists (used to count statement charges no pair
    claims). tie_out: the check_tie_out result dict from
    src.card_rec, or None.

    Checks, independently of the matcher: every pair's
    two amounts agree (absolute value for payments,
    where the two sides carry opposite signs); no
    statement line serves in two pairs; no book record
    serves in two pairs; and the statement tie-out
    re-adds when the file carried balances. Statement
    charges matched to nothing are a note, not a
    problem - the page already lists them as possible
    unrecorded charges."""
    findings = []

    def _label(row, fallback):
        text = str((row or {}).get("description")
                   or (row or {}).get("vendor") or "").strip()
        when = str((row or {}).get("date") or "").strip()
        if text:
            return text + (" on " + when if when else "")
        return fallback

    seen_stmt = {}
    seen_book = {}
    for pos, pair in enumerate(pairs or [], start=1):
        srow = (pair or {}).get("statement") or {}
        brow = (pair or {}).get("book") or {}
        kind = str((pair or {}).get("kind") or "charge")
        label = _label(srow, "Statement line %d" % pos)
        samount = _pick(srow, ["amount"])
        bamount = _pick(brow, ["amount"])
        if samount is None or bamount is None:
            findings.append({
                "level": "problem",
                "message": ("Pair %d (%s): an amount in "
                            "this pair cannot be read, so "
                            "the pair cannot be verified."
                            % (pos, label)),
            })
        elif kind == "payment":
            if abs(abs(samount) - abs(bamount)) > 0.005:
                findings.append({
                    "level": "problem",
                    "message": (
                        "Card payment %s: the statement "
                        "shows %s paid but the book record "
                        "shows %s - a difference of %s."
                        % (label, _money(abs(samount)),
                           _money(abs(bamount)),
                           _money(abs(abs(samount)
                                      - abs(bamount))))),
                })
        elif abs(samount - bamount) > 0.005:
            findings.append({
                "level": "problem",
                "message": (
                    "Card charge %s: the statement shows "
                    "%s but the book record shows %s - a "
                    "difference of %s."
                    % (label, _money(samount),
                       _money(bamount),
                       _money(abs(samount - bamount)))),
            })
        si = (pair or {}).get("statement_index")
        if si is not None:
            seen_stmt.setdefault(si, []).append(pos)
        bj = (pair or {}).get("book_index")
        if bj is not None:
            seen_book.setdefault(bj, []).append(pos)
    for si, positions in seen_stmt.items():
        if len(positions) > 1:
            row = {}
            if statement_rows and isinstance(si, int) \
                    and 0 <= si < len(statement_rows):
                row = statement_rows[si]
            findings.append({
                "level": "problem",
                "message": (
                    "Statement line %s appears in %d "
                    "pairs (pairs %s) - one statement line "
                    "cannot settle two book records."
                    % (_label(row, "at position %d"
                              % (si + 1)),
                       len(positions),
                       " and ".join(str(p) for p in positions))),
            })
    for bj, positions in seen_book.items():
        if len(positions) > 1:
            row = {}
            if book_rows and isinstance(bj, int) \
                    and 0 <= bj < len(book_rows):
                row = book_rows[bj]
            findings.append({
                "level": "problem",
                "message": (
                    "Book record %s appears in %d pairs "
                    "(pairs %s) - one book record cannot "
                    "settle two statement lines."
                    % (_label(row, "at position %d"
                              % (bj + 1)),
                       len(positions),
                       " and ".join(str(p) for p in positions))),
            })
    if tie_out is not None:
        if tie_out.get("available"):
            if not tie_out.get("ok"):
                findings.append({
                    "level": "problem",
                    "message": (
                        "Card statement tie-out is off by "
                        "%s: opening %s plus the statement "
                        "lines comes to %s, but the "
                        "statement closing balance is %s."
                        % (_money(abs(
                            tie_out.get("difference") or 0)),
                           _money(tie_out.get("opening")),
                           _money(tie_out.get(
                               "closing_computed")),
                           _money(tie_out.get(
                               "closing_stated")))),
                })
        else:
            findings.append({
                "level": "note",
                "message": (
                    "The statement file carried no "
                    "opening/closing balances, so the "
                    "balance tie-out could not be "
                    "re-checked - the pair checks above "
                    "still stand."),
            })
    if statement_rows:
        claimed = {(pair or {}).get("statement_index")
                   for pair in (pairs or [])}
        unclaimed = 0
        for i, row in enumerate(statement_rows):
            amount = _pick(row, ["amount"])
            if amount is not None and amount > 0 \
                    and i not in claimed:
                unclaimed += 1
        if unclaimed:
            findings.append({
                "level": "note",
                "message": (
                    "%d statement charge(s) matched no "
                    "book record - they may be unrecorded "
                    "expenses; they are listed on the "
                    "page, and nothing was created for "
                    "them." % unclaimed),
            })
    return findings


def summarize(findings):
    """(problems, notes) counts for a review-note header."""
    problems = sum(1 for f in findings if f.get("level") == "problem")
    notes = sum(1 for f in findings if f.get("level") == "note")
    return problems, notes

"""v59: Credit Card Reconciliation engine.

Pure python (standard library only), in the same style as
src/duplicates.py, src/anomalies.py and src/bundles.py:
rules only, no AI calls, and it changes nothing - it
reports matches and leftovers, the accountant decides.

The job, in one paragraph: a credit card statement says
what the card company thinks happened; the books say what
the business recorded. This module lines the two up.
Charges on the statement are matched to expense records
in the books; payments on the statement are matched to
payment records in the books. Whatever is left over is
reported, never fixed: a statement charge with no book
record is a possible unrecorded charge (flagged, never
auto-created), and a book record with no statement line
may be a duplicate entry, a personal charge, or a charge
on a different card.

Sign and type conventions (the documented choice):
  - Inside this module a statement line's amount is
    signed: charges POSITIVE, payments/credits NEGATIVE.
  - A statement file may instead carry a "type" column
    (charge / payment / credit). normalize_amount() folds
    the two together: a row typed payment or credit is
    forced negative, a row typed charge is forced
    positive, whatever sign the file used.
  - On the books side, a record counts as a card PAYMENT
    record when its type says so (contains "pay"), or its
    description says "payment", or its amount is
    negative. Payment records are matched by absolute
    amount, so a books entry recorded as +500 "Payment to
    card" still matches a -500 statement payment line.

Matching rule: the amounts must agree to the cent (this
module never pairs two different amounts), the dates
must fall inside the window (default 5 days - card
charges often post a day or two after the books entry),
and the descriptions must look related (or the dates
must be the same day). Candidates are scored and taken
greedily, best first, one-to-one: a statement line can
never take two book records, and a book record can never
settle two statement lines.

Tie-out: when the statement file carries an opening and
a closing balance, check_tie_out re-adds them:
opening + every signed line = closing, to the cent.
When the balances are absent the tie-out reports itself
unavailable - it never guesses a balance.
"""

import difflib
import math
import re
from datetime import datetime

__all__ = [
    "normalize_amount",
    "extract_balances",
    "match_card_records",
    "check_tie_out",
]

_CENT = 0.005


# ------------------------------------------------------------------
# Small helpers (same shapes as reviewer.py / anomalies.py)
# ------------------------------------------------------------------

def _num(value):
    """Best-effort float from a cell: handles $, commas,
    (123.45) negatives and blanks. None when unreadable."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    text = str(value).strip()
    if not text:
        return None
    negative = text.startswith("(") and text.endswith(")")
    text = text.replace("$", "").replace(",", "")
    text = text.replace("(", "").replace(")", "").strip()
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    if not math.isfinite(number):
        return None
    return -abs(number) if negative else number


def _parse_date(value):
    """Parse a date/datetime/'YYYY-MM-DD' string to a
    date, or None."""
    if value is None:
        return None
    if hasattr(value, "year") and hasattr(value, "month") \
            and hasattr(value, "day"):
        try:
            return datetime(value.year, value.month,
                            value.day).date()
        except Exception:
            return None
    text = str(value).strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y",
                "%Y/%m/%d", "%m-%d-%Y", "%b %d, %Y",
                "%B %d, %Y", "%d %b %Y"):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        return None


def _norm_text(value):
    """Lowercase, punctuation to spaces, collapsed - the
    text two descriptions are compared on."""
    text = str(value or "").lower()
    text = re.sub(r"[^a-z0-9 ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _similarity(a, b):
    """0..1 description similarity: SequenceMatcher on
    the normalised text, with a floor of 0.8 when one
    side's words are all contained in the other's
    ('staples' inside 'staples store 8821')."""
    ta, tb = _norm_text(a), _norm_text(b)
    if not ta or not tb:
        return 0.0
    ratio = difflib.SequenceMatcher(None, ta, tb).ratio()
    wa, wb = set(ta.split()), set(tb.split())
    if wa and wb and (wa <= wb or wb <= wa):
        ratio = max(ratio, 0.8)
    return ratio


def _date_of(row):
    return _parse_date(row.get("date"))


def _amount_of(row):
    return _num(row.get("amount"))


# ------------------------------------------------------------------
# Statement conventions: type column + balances
# ------------------------------------------------------------------

def normalize_amount(amount, type_text=None):
    """Fold a raw amount and an optional type label into
    the module's signed convention.

    amount: the raw cell (number or string) or None.
    type_text: the row's type/kind value, if the file
    has one. Text containing "pay" or "credit" forces
    the amount negative (money back to the card
    company); text containing "charge", "purchase" or
    "debit" forces it positive. With no usable type the
    amount's own sign is trusted.

    Returns a float, or None when the amount cannot be
    read at all."""
    number = _num(amount)
    if number is None:
        return None
    kind = str(type_text or "").strip().lower()
    if "pay" in kind or "credit" in kind or "cr" == kind:
        return -abs(number)
    if "charge" in kind or "purchase" in kind \
            or "debit" in kind or "dr" == kind:
        return abs(number)
    return number


def extract_balances(rows):
    """Find (opening_balance, closing_balance) in raw
    statement rows (dicts, any column casing).

    Two layouts are recognised:
    1. Explicit opening_balance / closing_balance
       columns (also beginning_balance / ending_balance):
       the first readable value in each wins.
    2. A running "balance" column: the closing balance
       is the last row's balance, and the opening
       balance is the first row's balance minus the
       first row's signed amount.

    Returns (None, None) when neither layout is present
    - the caller then says the tie-out cannot be
    checked instead of guessing."""
    opening = None
    closing = None
    first_balance = None
    last_balance = None
    first_amount = None
    for row in rows or []:
        lowered = {}
        for key, value in (row or {}).items():
            lowered[str(key).strip().lower()] = value
        if opening is None:
            opening = _num(
                lowered.get("opening_balance",
                            lowered.get("beginning_balance")))
        if closing is None:
            closing = _num(
                lowered.get("closing_balance",
                            lowered.get("ending_balance")))
        balance = _num(lowered.get("balance"))
        if balance is not None:
            if first_balance is None:
                first_balance = balance
                first_amount = normalize_amount(
                    lowered.get("amount"),
                    lowered.get("type",
                                lowered.get("kind")))
            last_balance = balance
    if opening is not None and closing is not None:
        return opening, closing
    if first_balance is not None and last_balance is not None \
            and first_amount is not None:
        return round(first_balance - first_amount, 2), last_balance
    return None, None


# ------------------------------------------------------------------
# The matcher
# ------------------------------------------------------------------

def _is_payment_book(row):
    """A books record counts as a card payment record
    when its type or description says payment, or its
    amount is negative."""
    kind = str(row.get("type") or row.get("kind")
               or "").lower()
    if "pay" in kind:
        return True
    if "payment" in _norm_text(row.get("description")):
        return True
    amount = _amount_of(row)
    return amount is not None and amount < 0


def _candidates(stmt_rows, book_rows, window_days, payments):
    """All scoreable (score, stmt_i, book_j) triples for
    one side (charges or payments)."""
    found = []
    for si, srow in stmt_rows:
        samount = _amount_of(srow)
        sdate = _date_of(srow)
        if samount is None or sdate is None:
            continue
        for bj, brow in book_rows:
            bamount = _amount_of(brow)
            bdate = _date_of(brow)
            if bamount is None or bdate is None:
                continue
            if payments:
                if abs(abs(samount) - abs(bamount)) > _CENT:
                    continue
            elif abs(samount - bamount) > _CENT:
                continue
            days = abs((sdate - bdate).days)
            if days > window_days:
                continue
            sim = _similarity(srow.get("description"),
                              brow.get("description"))
            if sim < 0.35 and days != 0:
                continue
            score = round(60.0 + 40.0 * sim - 5.0 * days, 2)
            if score < 55.0:
                continue
            found.append((score, -days, si, bj))
    found.sort(key=lambda item: (-item[0], item[1], item[2],
                                 item[3]))
    return found


def match_card_records(statement_rows, book_rows, window_days=5):
    """Match card statement lines to books records.

    statement_rows / book_rows: lists of dicts with
    date / description / amount (books rows may also
    carry type / vendor; a vendor is used as the
    description when the description is blank).

    Returns a dict:
      pairs: [{statement, book, kind, score,
               statement_index, book_index}] - the
               original row dicts, indices are the
               rows' positions in the input lists;
      statement_unmatched: statement rows in no pair;
      book_unmatched: book rows in no pair.
    Inputs are never mutated and never reordered in the
    unmatched lists."""
    stmt = list(statement_rows or [])
    book = list(book_rows or [])

    def _desc(row):
        text = str(row.get("description") or "").strip()
        if not text:
            text = str(row.get("vendor") or "").strip()
        return text

    stmt_view = [{"date": r.get("date"), "description": _desc(r),
                  "amount": r.get("amount")} for r in stmt]
    book_view = [{"date": r.get("date"), "description": _desc(r),
                  "amount": r.get("amount"),
                  "type": r.get("type") or r.get("kind")}
                 for r in book]

    stmt_charges = [(i, stmt_view[i]) for i in range(len(stmt))
                    if (_amount_of(stmt_view[i]) or 0) > 0]
    stmt_payments = [(i, stmt_view[i]) for i in range(len(stmt))
                     if (_amount_of(stmt_view[i]) or 0) < 0]
    book_charges = [(j, book_view[j]) for j in range(len(book))
                    if not _is_payment_book(book_view[j])
                    and (_amount_of(book_view[j]) or 0) > 0]
    book_payments = [(j, book_view[j]) for j in range(len(book))
                     if _is_payment_book(book_view[j])]

    pairs = []
    used_stmt = set()
    used_book = set()
    for kind, srows, brows, payments in (
            ("charge", stmt_charges, book_charges, False),
            ("payment", stmt_payments, book_payments, True)):
        for score, _negdays, si, bj in _candidates(
                srows, brows, window_days, payments):
            if si in used_stmt or bj in used_book:
                continue
            used_stmt.add(si)
            used_book.add(bj)
            pairs.append({
                "statement": stmt[si],
                "book": book[bj],
                "kind": kind,
                "score": score,
                "statement_index": si,
                "book_index": bj,
            })
    pairs.sort(key=lambda p: p["statement_index"])
    return {
        "pairs": pairs,
        "statement_unmatched": [
            stmt[i] for i in range(len(stmt))
            if i not in used_stmt],
        "book_unmatched": [
            book[j] for j in range(len(book))
            if j not in used_book],
    }


# ------------------------------------------------------------------
# Tie-out
# ------------------------------------------------------------------

def check_tie_out(statement_rows, opening_balance, closing_balance):
    """Re-add the statement: opening + every signed
    line must equal the closing balance, to the cent.

    Returns a dict:
      available: False when either balance is missing
        (nothing is guessed);
      opening / closing_stated / closing_computed /
      difference / ok when available. difference is
      computed - stated, so a planted $7.50 error shows
      as exactly 7.50 (or -7.50)."""
    opening = _num(opening_balance)
    closing = _num(closing_balance)
    if opening is None or closing is None:
        return {"available": False, "ok": False,
                "opening": opening, "closing_stated": closing,
                "closing_computed": None, "difference": None}
    total = 0.0
    for row in statement_rows or []:
        amount = _amount_of(row)
        if amount is not None:
            total += amount
    computed = round(opening + total, 2)
    difference = round(computed - closing, 2)
    return {"available": True, "ok": difference == 0,
            "opening": round(opening, 2),
            "closing_stated": round(closing, 2),
            "closing_computed": computed,
            "difference": difference}

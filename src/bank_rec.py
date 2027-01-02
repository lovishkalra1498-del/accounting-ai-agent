"""Bank reconciliation to real balances.

Why this exists: the old tie-out compared the two files
only with themselves, so its "unexplained difference" was
$0.00 whatever was missing or invented. A reconciliation
has to start from two figures that come from OUTSIDE the
line files - the ending balance printed on the bank
statement and the cash balance in the general ledger - and
bring each one to the same adjusted balance:

  statement ending balance        GL ending balance
  + deposits in transit           + bank credits not in books
  - outstanding checks/payments   - bank charges not in books
  = adjusted bank balance         = adjusted book balance

Difference between the two = unexplained. Never assumed.

Rules
- A missing balance or statement date means NOT VERIFIED.
  It is never treated as zero.
- A zero difference alone is not RECONCILED. Bank-only
  items still need a book entry, and stale or possibly
  mis-paired items still need a person to look.
- Last month's open items can be carried in, from both
  sides: checks the bank had not cleared, and bank charges
  the books had not recorded. Each stays open until the
  other side catches up.
- Money is added in whole cents.
- Nothing is posted. AI drafts, the accountant decides.

Known limit: a false entry that is really in the GL
balance looks like a deposit in transit or an outstanding
payment. Arithmetic cannot catch that; the stale-item
flag and the reviewer are the controls for it.
"""
import re
from decimal import ROUND_HALF_UP, Decimal

import pandas as pd
from rapidfuzz import fuzz

from src.importer import clean_number, parse_dates, read_any
from src.smart_match import smart_match

NOT_VERIFIED = "NOT VERIFIED"
DOES_NOT_TIE = "DOES NOT TIE OUT"
OPEN_ITEMS = "TIES OUT - OPEN ITEMS"
RECONCILED = "RECONCILED"

BANK_ONLY = "Bank only"
BOOKS_ONLY = "Books only"

UNEXPLAINED = "Unexplained difference (must be 0)"

STALE_DEPOSIT_DAYS = 5
STALE_PAYMENT_DAYS = 30
PRIOR_MIN_SCORE = 70

_BANK_CHARGE = re.compile(
    r"\b(fees?|charges?|interest|commissions?)\b", re.I)
_CHECK_NO = re.compile(
    r"\b(?:check|cheque|chk|ck)\s*(?:no\.?|number|#)?\s*#?\s*(\d+)",
    re.I)
_CARRY_COLUMNS = ["date", "description", "amount", "side"]
_OPEN_COLUMNS = ["side", "date", "description", "amount",
                 "days_outstanding", "type", "action", "flag"]


def _cents(value):
    """Whole cents, or None when there is no usable number."""
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
        number = Decimal(str(value).replace(",", "")
                         .replace("$", "").strip())
        if not number.is_finite():
            return None
        return int((number * 100).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP))
    except Exception:
        return None


def _dollars(cents):
    return float("nan") if cents is None else cents / 100


def _sum(frame):
    return sum(_cents(a) or 0 for a in frame["amount"])


def _fmt(cents):
    return ("-" if cents < 0 else "") + "$" + format(
        abs(cents) / 100, ",.2f")


def _check_no(text):
    found = _CHECK_NO.search(str(text))
    return found.group(1).lstrip("0") if found else None


def _empty_carry():
    return pd.DataFrame({
        "date": pd.Series(dtype="datetime64[ns]"),
        "description": pd.Series(dtype="object"),
        "amount": pd.Series(dtype="float64"),
        "side": pd.Series(dtype="object")})


def _prior_frame(prior):
    if prior is None or len(prior) == 0:
        return _empty_carry()
    out = prior[_CARRY_COLUMNS[:3]].copy()
    out["side"] = (prior["side"] if "side" in prior.columns
                   else BOOKS_ONLY)
    out["date"] = pd.to_datetime(out["date"])
    out["description"] = (out["description"].astype(str)
                          .str.strip().str.upper())
    return out.reset_index(drop=True)


def read_prior_items(source):
    """Last month's open items from a CSV: date, description,
    amount and an optional side ("Bank only" / "Books only";
    no side means Books only). An unreadable row is an error,
    never skipped."""
    raw = read_any(source)
    absent = [c for c in _CARRY_COLUMNS[:3] if c not in raw.columns]
    if absent:
        raise ValueError("The file needs these columns: "
                         + ", ".join(absent) + ".")
    out = pd.DataFrame({
        "date": parse_dates(raw["date"]),
        "description": raw["description"].fillna("").astype(str),
        "amount": raw["amount"].apply(clean_number)})
    if out[["date", "amount"]].isna().any().any():
        raise ValueError("One or more rows have no readable date "
                         "or amount.")
    side = (raw["side"].fillna("").astype(str).str.strip()
            if "side" in raw.columns else pd.Series("", index=raw.index))
    side = side.str.lower().map({
        "bank only": BANK_ONLY, "books only": BOOKS_ONLY,
        "": BOOKS_ONLY})
    if side.isna().any():
        raise ValueError("Side must be 'Bank only' or 'Books only'.")
    out["side"] = side
    return out.reset_index(drop=True)


def _clear_prior(current, prior, current_is_bank):
    """Pair leftover lines with last month's open items from
    the other side.

    Same amount, dated on or after the item, and either the
    same check number or a similar description. Two different
    check numbers never pair.
    """
    rows, used_current, used_prior = [], [], set()
    for ci, c in current.iterrows():
        best, best_key = None, None
        for pi, p in prior.iterrows():
            if (pi in used_prior
                    or _cents(c["amount"]) != _cents(p["amount"])
                    or c["date"] < p["date"]):
                continue
            nc = _check_no(c["description"])
            np_ = _check_no(p["description"])
            if nc and np_ and nc != np_:
                continue
            same_no = bool(nc and nc == np_)
            score = 100 if same_no else round(
                fuzz.token_set_ratio(
                    c["description"], p["description"]))
            if score < PRIOR_MIN_SCORE:
                continue
            key = (same_no, score, -pi)
            if best_key is None or key > best_key:
                best, best_key = pi, key
        if best is None:
            continue
        p = prior.loc[best]
        used_prior.add(best)
        used_current.append(ci)
        on_bank, on_books = (c, p) if current_is_bank else (p, c)
        rows.append({
            "date_bank": on_bank["date"],
            "description_bank": on_bank["description"],
            "amount": c["amount"],
            "date_gl": on_books["date"],
            "description_gl": on_books["description"],
            "match_type": "Prior period",
            "confidence": best_key[1],
            "reason": (
                "Open last month, "
                + ("cleared the bank" if current_is_bank
                   else "booked") + " this month - "
                + ("same check number" if best_key[0] else
                   "descriptions %d%% similar" % best_key[1])),
        })
    return (pd.DataFrame(rows), current.drop(index=used_current),
            prior.drop(index=list(used_prior)))


def _join(frames):
    frames = [f for f in frames if len(f)]
    if not frames:
        return None
    return pd.concat(frames, ignore_index=True)


def _open_items(bank_only, book_only, as_of):
    book_amounts = [_cents(a) for a in book_only["amount"]]
    bank_amounts = [_cents(a) for a in bank_only["amount"]]
    rows = []
    for _, r in bank_only.iterrows():
        cents = _cents(r["amount"]) or 0
        charge = bool(_BANK_CHARGE.search(str(r["description"])))
        flag = ""
        if cents in book_amounts:
            flag = ("Same amount is also open in the books - "
                    "may be one item recorded on another date")
        elif not charge:
            flag = "Not in the books - find out what it is"
        rows.append({
            "side": BANK_ONLY, "date": r["date"],
            "description": r["description"],
            "amount": _dollars(cents),
            "type": ("Bank charge or interest" if charge else
                     "Bank credit not in books" if cents > 0 else
                     "Bank payment not in books"),
            "action": "Record in the GL after review",
            "flag": flag})
    for _, r in book_only.iterrows():
        cents = _cents(r["amount"]) or 0
        deposit = cents > 0
        flag = ""
        if cents in bank_amounts:
            flag = ("Same amount is also open at the bank - "
                    "may be one item recorded on another date")
        elif as_of is not None:
            days = (as_of - r["date"]).days
            limit = (STALE_DEPOSIT_DAYS if deposit
                     else STALE_PAYMENT_DAYS)
            if days > limit:
                flag = ("%d days old at the statement date - "
                        "confirm it is real" % days)
        rows.append({
            "side": BOOKS_ONLY, "date": r["date"],
            "description": r["description"],
            "amount": _dollars(cents),
            "type": ("Deposit in transit" if deposit
                     else "Outstanding check or payment"),
            "action": "Carry forward until the bank clears it",
            "flag": flag})
    out = pd.DataFrame(rows, columns=_OPEN_COLUMNS)
    if as_of is not None and len(out):
        out["days_outstanding"] = [
            (as_of - d).days for d in out["date"]]
    return out


def _completeness(label, opening, lines, ending):
    """opening + every line = ending, for one file."""
    if opening is None or ending is None:
        return {"item": label, "result": "Not checked",
                "detail": "Enter the opening balance to check "
                          "that no line is missing."}
    gap = ending - (opening + lines)
    if gap == 0:
        return {"item": label, "result": "Pass",
                "detail": "Opening balance plus every line "
                          "equals the ending balance."}
    return {"item": label, "result": "Fail",
            "detail": "Opening balance plus every line misses "
                      "the ending balance by " + _fmt(gap)
                      + " - a line is missing, extra or misread."}


def reconcile_bank(bank, gl, statement_ending=None,
                   gl_ending=None, statement_date=None,
                   statement_opening=None, gl_opening=None,
                   prior_items=None):
    """Reconcile one account. Returns a dict:

    status, message, unexplained (float or None), proof,
    checks, open_items, carry_forward, matched,
    unmatched_bank, unmatched_gl, bank, gl.
    The unmatched frames include prior items still open.
    The last row of proof is always the unexplained
    difference, NaN when it could not be worked out.
    """
    s_end, g_end = _cents(statement_ending), _cents(gl_ending)
    s_open, g_open = _cents(statement_opening), _cents(gl_opening)
    as_of = None
    if statement_date is not None:
        as_of = pd.to_datetime(statement_date, errors="coerce")
        as_of = None if pd.isna(as_of) else as_of.normalize()

    bank = bank.reset_index(drop=True)
    gl = gl.reset_index(drop=True)
    late_bank = late_gl = 0
    if as_of is not None:
        late_bank = int((bank["date"].dt.normalize() > as_of).sum())
        late_gl = int((gl["date"].dt.normalize() > as_of).sum())
        bank = bank[bank["date"].dt.normalize() <= as_of
                    ].reset_index(drop=True)
        gl = gl[gl["date"].dt.normalize() <= as_of
                ].reset_index(drop=True)

    matched, bank_only, book_only = smart_match(bank, gl)
    prior = _prior_frame(prior_items)
    cleared, bank_only, old_books = _clear_prior(
        bank_only, prior[prior["side"] == BOOKS_ONLY], True)
    booked, book_only, old_bank = _clear_prior(
        book_only, prior[prior["side"] == BANK_ONLY], False)
    matched_all = _join([matched, cleared, booked])
    matched = matched if matched_all is None else matched_all
    for old in (old_books, old_bank):
        old["source"] = "PRIOR"
    if len(old_books):
        book_only = _join([book_only, old_books])
    if len(old_bank):
        bank_only = _join([bank_only, old_bank])

    book_cents = [_cents(a) or 0 for a in book_only["amount"]]
    bank_cents = [_cents(a) or 0 for a in bank_only["amount"]]
    transit = sum(c for c in book_cents if c > 0)
    outstanding = sum(c for c in book_cents if c < 0)
    credits = sum(c for c in bank_cents if c > 0)
    charges = sum(c for c in bank_cents if c < 0)

    adj_bank = None if s_end is None else s_end + transit + outstanding
    adj_book = None if g_end is None else g_end + credits + charges
    missing = [name for name, value in (
        ("the statement ending balance", s_end),
        ("the GL ending balance", g_end),
        ("the statement date", as_of)) if value is None]
    diff = None if missing else adj_bank - adj_book

    proof = pd.DataFrame([
        {"item": item, "amount": _dollars(cents)}
        for item, cents in (
            ("Statement ending balance", s_end),
            ("Add: deposits in transit", transit),
            ("Less: outstanding checks and payments", outstanding),
            ("Adjusted bank balance", adj_bank),
            ("GL ending balance", g_end),
            ("Add: bank credits not in the books", credits),
            ("Less: bank charges and payments not in the books",
             charges),
            ("Adjusted book balance", adj_book),
            (UNEXPLAINED, diff))])

    open_items = _open_items(bank_only, book_only, as_of)
    checks = [
        _completeness("All bank lines present", s_open,
                      _sum(bank), s_end),
        _completeness("All GL lines present", g_open,
                      _sum(gl), g_end)]
    if late_bank or late_gl:
        checks.append({
            "item": "Cut-off", "result": "Note",
            "detail": "%d bank and %d GL line(s) dated after the "
                      "statement date were left out."
                      % (late_bank, late_gl)})

    flagged = int((open_items["flag"] != "").sum())
    failed = [c for c in checks if c["result"] == "Fail"]
    if missing:
        status = NOT_VERIFIED
        message = "Enter " + ", ".join(missing) + "."
    elif diff != 0:
        status = DOES_NOT_TIE
        message = ("%s is unexplained."
                   % _fmt(diff))
        if failed:
            message += " Start here: " + " ".join(
                c["item"] + ": " + c["detail"] for c in failed)
    elif len(bank_only) or flagged or failed:
        status = OPEN_ITEMS
        message = (
            "Balances agree, but this is not finished: %d item(s) "
            "to record in the books, %d flagged to look into, "
            "%d completeness check(s) failed."
            % (len(bank_only), flagged, len(failed)))
    else:
        status = RECONCILED
        message = ("Both adjusted balances are %s."
                   % _fmt(adj_bank))
    checks.insert(0, {"item": "Status", "result": status,
                      "detail": message})

    carry = _join([
        frame[_CARRY_COLUMNS[:3]].assign(side=side)
        for frame, side in ((bank_only, BANK_ONLY),
                            (book_only, BOOKS_ONLY))])
    carry = _empty_carry() if carry is None else carry
    return {
        "status": status, "message": message,
        "unexplained": None if diff is None else diff / 100,
        "proof": proof, "checks": pd.DataFrame(checks),
        "open_items": open_items, "carry_forward": carry,
        "matched": matched, "unmatched_bank": bank_only,
        "unmatched_gl": book_only, "bank": bank, "gl": gl,
    }


def saved_status(result):
    """(status, message) of a stored close run. A run saved
    before this check existed proved nothing: NOT VERIFIED."""
    checks = (result or {}).get("rec_checks")
    try:
        row = checks[checks["item"] == "Status"].iloc[0]
        return str(row["result"]), str(row["detail"])
    except Exception:
        return NOT_VERIFIED, (
            "This run has no balance check - run it again with "
            "the ending balances.")

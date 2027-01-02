"""Bundle Finder - rules core (v57).

A fourth look at the close, aimed at one specific shape
the one-to-one matcher cannot see: a single bank deposit
that is really a BUNDLE of several book receipts. The
matcher (src/smart_match.py) only pairs one bank line to
one book line of exactly the same amount, so a $2,000
deposit against receipts of $800 + $700 + $500 never
matches - all four lines sit unmatched, and the accountant
has to spot the bundle in their head.

This module does that spotting. It searches the unmatched
lines for groups of receipts that add up EXACTLY to an
unmatched deposit, and FLAGS each likely bundle with the
full breakdown. Like the Reviewer and the Radar, it only
flags - it never matches, changes, or posts anything. The
accountant confirms or rejects every suggestion; a
confirmed bundle is simply an explained timing item.

Two shapes are detected:

- FULL BUNDLE: 2-5 unmatched GL receipts whose amounts
  sum exactly (to the cent) to one unmatched bank deposit.
- SPLIT BUNDLE (the case that hides short payments): one
  receipt from the bundle already cleared as its own bank
  line and was matched one-to-one, while the rest of the
  bundle is still in transit as a single deposit. The
  suggestion names the part that already cleared (with
  the date it cleared) and how much is still in transit.

Rows are dicts with flexible column names, matched the
way reviewer.py matches them:
    date:   "date" / "invoice_date" / "bill_date" /
            "payment_date" - a date, a datetime, or text
            like "2026-11-03" or "11/03/2026"
    text:   "description" / "desc" / "name" / "vendor" /
            "party"
    amount: "amount" / "invoice_amount" / "total"

matched_pairs, when given, is a list of pairs the matcher
already made, each either {"bank": row, "gl": row} or a
flat row whose own date/description/amount stand for both
sides (the matcher only pairs equal amounts, so one
amount serves both). Only the GL side of a pair can be
named as a cleared-separately part of a split bundle.

Date window: a receipt can only belong to a deposit if
its date falls within WINDOW_DAYS_BEFORE (10) days
before the deposit date and WINDOW_DAYS_AFTER (3) days
after it. Receipts are normally recorded on or before
the day the deposit clears; the small after-allowance
covers dating differences between the books and the
bank. Rows with no readable date are only used when the
deposit itself has no readable date either (amount-only
matching, kept deliberately rare).

Selection rules (so the output stays calm and singular):
- Bank lines are considered in date order (unreadable
  dates last). Each bank line gets AT MOST ONE suggestion
  - the best one: fewest receipts first, then the subset
  whose dates sit closest to the deposit date. If that
  winning subset can be extended by a cleared-separately
  receipt from the same window, the split form is shown
  instead, because it explains more.
- A GL receipt used in one suggestion is never reused
  in another, and a cleared receipt is named in at most
  one split suggestion.

Performance caps (documented, deliberately firm):
- At most MAX_BANK_LINES (50) unmatched bank lines and
  MAX_GL_LINES (50) unmatched GL lines are considered.
- Per bank line, at most MAX_CANDIDATES (30) GL receipts
  inside the window, closest dates first, are searched.
- Subsets are tried smallest first (2, 3, 4, 5 parts)
  and the search stops at the first exact sum found, so
  the common cases finish almost instantly.
- Money-out lines (amount <= 0) are never bundle
  targets or parts - bundles are deposits. They are
  skipped, never crash the search.

Every suggestion is a dict:
    {"kind": "full" | "split",
     "bank": the bank row, as given,
     "gl_rows": [the unmatched GL rows in the bundle],
     "cleared_rows": [split only - the already-matched
        GL row(s), each copied and annotated with
        "cleared_bank_date" and "cleared_bank_description"
        when the pair carried them],
     "total": the original bundle total (for a full
        bundle, the deposit amount; for a split bundle,
        the deposit plus the cleared part),
     "bank_amount": the unmatched deposit amount,
     "in_transit": the amount still in transit (the
        deposit amount - for a full bundle that is the
        whole deposit),
     "message": plain-English breakdown, ready to show,
     "confidence": "Strong" | "Possible",
     "confidence_reason": why it earned that rating,
     "why": one plain-English sentence on why the flag
        matters, in words a non-accountant owner follows,
     "evidence": {"parts": [{date, description, amount}
        for every receipt in the bundle],
        "cleared": [{date, description, amount,
        bank_date, bank_description} for every part that
        already cleared separately],
        "arithmetic": the sum, written out in full}}

Firm-grade layer (v57, Deloitte-standard pass):
- EVIDENCE TRAIL: the "evidence" entry above - every
  record involved and the arithmetic in full, so the
  accountant never takes a flag on faith.
- CONFIDENCE: exact sum alone earns "Possible". It
  earns "Strong" only when the parts' dates also sit
  within 3 days of the deposit AND the descriptions
  look related (a word of 3+ letters, ignoring generic
  words like "bank" or "payment", shared by at least
  two of the records involved). Anything else is
  "Possible", with the reason naming what fell short.
- DECISION LOG: decision_log_row() below builds one
  audit row per Confirm / Not a bundle decision -
  timestamp, who decided ("You": the app has no login),
  the decision, and the suggestion's full evidence
  summary - for the app to keep in session state and
  offer as a CSV download.
- REVIEWER INTEGRATION: confirmed bundles are re-checked
  by review_bundles() in src/reviewer.py (extended in
  this package): parts must still sum to the whole, and
  no receipt may serve in two confirmed bundles.
"""

import itertools
import math
import re
from collections import Counter
from datetime import date, datetime

_CENT = 0.011  # one cent, with float slack
_SUM_TOL = 0.005  # half a cent: sums of cent-rounded amounts
# must land on the target to the cent - a sum that is a
# cent out is a near miss, not a bundle (the near-miss
# check elsewhere in the app owns those)

WINDOW_DAYS_BEFORE = 10
WINDOW_DAYS_AFTER = 3
MIN_PARTS = 2
MAX_PARTS = 5
MAX_BANK_LINES = 50
MAX_GL_LINES = 50
MAX_CANDIDATES = 30

_DATE_NAMES = ("date", "invoice_date", "bill_date", "payment_date")
_TEXT_NAMES = ("description", "desc", "name", "vendor", "party")
_AMOUNT_NAMES = ("amount", "invoice_amount", "total")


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
    for name in names:
        if name in row and row[name] is not None:
            return row[name]
    return None


def _money(x):
    return "$%s" % format(round(float(x), 2), ",.2f")


def _date(value):
    """Best-effort date; None when the value is unusable."""
    if value is None or value != value:  # NaN / NaT
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text or text.lower() == "nan":
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(text[:10], fmt).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        return None


def _date_text(d):
    return d.isoformat() if d is not None else None


def _label(row):
    """The row's description text, or a plain fallback."""
    text = _pick(row, _TEXT_NAMES)
    label = str(text).strip() if text is not None else ""
    if not label or label.lower() == "nan":
        label = "Receipt"
    return label


def _describe(row):
    """'Receipt A $800.00' - description plus amount."""
    return "%s %s" % (_label(row),
                      _money(_num(_pick(row, _AMOUNT_NAMES))))


_STOPWORDS = {"the", "and", "for", "bank", "deposit", "payment",
              "transfer", "credit", "debit", "from", "with",
              "ach", "chk"}


def _tokens(text):
    """Meaningful words in a description (3+ letters,
    generic banking words removed)."""
    if text is None:
        return set()
    words = re.split(r"[^a-z0-9]+", str(text).lower())
    return {w for w in words if len(w) >= 3 and w not in _STOPWORDS}


def _confidence(bank_row, bank_date, combo, cleared_entry):
    """Rate a suggestion Strong or Possible, with the reason.

    Strong needs all three: the exact sum (always true
    here), every part dated within 3 days of the deposit,
    and descriptions that look related - a meaningful
    word shared by at least two of the records involved.
    Anything less is Possible, and the reason says which
    leg fell short. Missing dates can never earn Strong:
    an unverifiable date is not a tight date.
    """
    distances = []
    dates_ok = bank_date is not None
    if dates_ok:
        for c in combo:
            if c[3] is None:
                dates_ok = False
                break
            distances.append(abs((bank_date - c[3]).days))
    if dates_ok and cleared_entry is not None:
        if cleared_entry["gl_date"] is None:
            dates_ok = False
        else:
            distances.append(
                abs((bank_date - cleared_entry["gl_date"]).days))
    spread = max(distances) if distances else None
    tight = dates_ok and spread is not None and spread <= 3

    token_sets = [_tokens(_pick(bank_row, _TEXT_NAMES))]
    for c in combo:
        token_sets.append(_tokens(_pick(c[1], _TEXT_NAMES)))
    if cleared_entry is not None:
        token_sets.append(
            _tokens(_pick(cleared_entry["gl"], _TEXT_NAMES)))
    counts = Counter()
    for token_set in token_sets:
        counts.update(token_set)
    related = any(n >= 2 for n in counts.values())

    if tight and related:
        return ("Strong",
                "Exact sum, dates within 3 days of the "
                "deposit, and the descriptions look related.")
    if tight:
        return ("Possible",
                "Exact sum and dates within 3 days of the "
                "deposit, but the descriptions do not look "
                "related.")
    if not dates_ok:
        date_issue = "some dates could not be read"
    else:
        date_issue = "the dates spread over %d days" % spread
    if related:
        return ("Possible",
                "Exact sum and the descriptions look "
                "related, but %s." % date_issue)
    return ("Possible",
            "Exact sum, but %s and the descriptions do "
            "not look related." % date_issue)


def _why(kind):
    """One plain-English sentence: why this flag matters."""
    if kind == "split":
        return ("Part of this bundle already cleared on "
                "its own line, so what is left can look "
                "like a partial match - forcing it into "
                "one could hide a short payment in the "
                "amount still in transit.")
    return ("If these receipts are forced into the wrong "
            "match, a short payment can hide inside this "
            "deposit - flagging the bundle keeps every "
            "part visible until you decide.")


def _evidence(bank_amount, combo, cleared_entry):
    """The full evidence trail for one suggestion: every
    record involved and the arithmetic written out."""
    parts = [{
        "date": _date_text(c[3]),
        "description": _label(c[1]),
        "amount": c[2],
    } for c in combo]
    cleared = []
    arithmetic = " + ".join(_money(c[2]) for c in combo)
    if cleared_entry is not None:
        cleared.append({
            "date": _date_text(cleared_entry["gl_date"]),
            "description": _label(cleared_entry["gl"]),
            "amount": cleared_entry["gl_amount"],
            "bank_date": _date_text(cleared_entry["bank_date"]),
            "bank_description": cleared_entry["bank_description"],
        })
        total = round(bank_amount + cleared_entry["gl_amount"], 2)
        cleared_when = _date_text(cleared_entry["bank_date"]
                                  or cleared_entry["gl_date"])
        arithmetic += " = %s (still in transit); %s + %s" % (
            _money(bank_amount), _money(bank_amount),
            _money(cleared_entry["gl_amount"]))
        arithmetic += " (already cleared"
        if cleared_when:
            arithmetic += " on %s" % cleared_when
        arithmetic += ") = %s (original bundle)" % _money(total)
    else:
        arithmetic += " = %s" % _money(bank_amount)
    return {"parts": parts, "cleared": cleared,
            "arithmetic": arithmetic}


def _in_window(gl_date, bank_date):
    if bank_date is None or gl_date is None:
        return bank_date is None and gl_date is None
    delta = (bank_date - gl_date).days
    return -WINDOW_DAYS_AFTER <= delta <= WINDOW_DAYS_BEFORE


def _prepare(rows, cap):
    """Normalise rows to (index, row, amount, date) tuples.

    Only positive, readable amounts are kept - bundles are
    deposits. The cap keeps the search bounded; rows are
    kept in the order given.
    """
    prepared = []
    for idx, row in enumerate(rows or []):
        if not isinstance(row, dict):
            continue
        amount = _num(_pick(row, _AMOUNT_NAMES))
        if amount is None or amount <= 0:
            continue
        prepared.append((idx, row, round(amount, 2),
                         _date(_pick(row, _DATE_NAMES))))
        if len(prepared) >= cap:
            break
    return prepared


def _prepare_pairs(matched_pairs):
    """Normalise matched pairs to cleared-GL candidates.

    Returns a list of dicts: {"gl": row, "gl_amount": float,
    "gl_date": date|None, "bank_date": date|None,
    "bank_description": str|None}.
    """
    cleared = []
    for pair in matched_pairs or []:
        if not isinstance(pair, dict):
            continue
        if "bank" in pair or "gl" in pair:
            gl_row = pair.get("gl") or {}
            bank_row = pair.get("bank") or {}
        else:
            gl_row = pair
            bank_row = pair
        if not isinstance(gl_row, dict):
            continue
        amount = _num(_pick(gl_row, _AMOUNT_NAMES))
        if amount is None or amount <= 0:
            continue
        bank_text = _pick(bank_row, _TEXT_NAMES)
        cleared.append({
            "gl": gl_row,
            "gl_amount": round(amount, 2),
            "gl_date": _date(_pick(gl_row, _DATE_NAMES)),
            "bank_date": _date(_pick(bank_row, _DATE_NAMES)),
            "bank_description": (str(bank_text).strip()
                                 if bank_text is not None else None),
        })
    return cleared


def _find_subset(candidates, target):
    """Smallest subset of candidates summing exactly to target.

    candidates: list of (idx, row, amount, date). Sizes are
    tried smallest first; within a size, the subset whose
    dates sit closest to the bank date wins (candidates are
    pre-sorted closest-first, and combinations are generated
    in that order, so the first exact sum at the smallest
    size is the winner).
    """
    amounts = sorted(c[2] for c in candidates)
    for size in range(MIN_PARTS, MAX_PARTS + 1):
        if len(amounts) < size:
            break
        # Cheap bounds prune: skip a size whose smallest
        # possible sum already overshoots the target, or
        # whose largest possible sum cannot reach it.
        if sum(amounts[:size]) - target >= _SUM_TOL:
            continue
        if target - sum(amounts[-size:]) >= _SUM_TOL:
            continue
        for combo in itertools.combinations(candidates, size):
            if abs(sum(c[2] for c in combo) - target) < _SUM_TOL:
                return list(combo)
    return None


def _full_message(bank_row, bank_amount, bank_date, parts):
    breakdown = " + ".join(_describe(c[1]) for c in parts)
    when = _date_text(bank_date)
    head = "Possible bundle: bank deposit %s" % _money(bank_amount)
    if when:
        head += " on %s" % when
    return (head + " = " + breakdown + ". Nothing was matched - "
            "confirm if these belong together.")


def _split_message(bank_row, bank_amount, bank_date, parts,
                   cleared_entry):
    breakdown = " + ".join(_describe(c[1]) for c in parts)
    cleared_row = cleared_entry["gl"]
    total = round(bank_amount + cleared_entry["gl_amount"], 2)
    cleared_when = _date_text(cleared_entry["bank_date"]
                              or cleared_entry["gl_date"])
    head = "Possible bundle: bank deposit %s" % _money(bank_amount)
    when = _date_text(bank_date)
    if when:
        head += " on %s" % when
    text = head + " = " + breakdown + ", and " + _describe(cleared_row)
    text += " already cleared separately"
    if cleared_when:
        text += " on %s" % cleared_when
    text += (" - the original bundle looks like %s, with %s "
             "still in transit. Nothing was matched - confirm "
             "if these belong together."
             % (_money(total), _money(bank_amount)))
    return text


def find_bundles(unmatched_bank_rows, unmatched_gl_rows,
                 matched_pairs=None):
    """Flag likely deposit bundles among the unmatched lines.

    See the module docstring for the rules, the window, the
    caps, and the exact shape of each suggestion.
    """
    bank_lines = _prepare(unmatched_bank_rows, MAX_BANK_LINES)
    gl_lines = _prepare(unmatched_gl_rows, MAX_GL_LINES)
    cleared = _prepare_pairs(matched_pairs)

    # Bank lines in date order (unreadable dates last) so the
    # calm, singular output is deterministic.
    bank_lines.sort(key=lambda b: (b[3] is None, b[3] or date.min))

    used_gl = set()       # indices into gl_lines
    used_cleared = set()  # indices into cleared
    suggestions = []

    for _b_idx, bank_row, bank_amount, bank_date in bank_lines:
        # Candidate receipts: unused, inside the window, and
        # (for a multi-part bundle) smaller than the deposit.
        cands = []
        for pos, (_g_idx, g_row, g_amount, g_date) in enumerate(gl_lines):
            if pos in used_gl:
                continue
            if g_amount > bank_amount + _CENT:
                continue
            if not _in_window(g_date, bank_date):
                continue
            cands.append((pos, g_row, g_amount, g_date))
        # Closest dates first, so the first exact sum found is
        # also the closest-dated one.
        if bank_date is not None:
            cands.sort(key=lambda c: (
                c[3] is None,
                abs((bank_date - c[3]).days) if c[3] else 0))
        cands = cands[:MAX_CANDIDATES]

        combo = _find_subset(cands, bank_amount)
        if combo is None:
            continue
        # Presentation order only: parts read in date
        # order (then description) in the message, the
        # evidence trail, and the decision log.
        combo = sorted(combo, key=lambda c: (
            c[3] is None, c[3] or date.min, _label(c[1])))

        # Split extension: an already-cleared receipt from the
        # same window can join the winning subset - then the
        # original bundle was bigger than this deposit, and
        # this deposit is only the part still in transit.
        cleared_entry = None
        total_parts = len(combo)
        if total_parts < MAX_PARTS:
            in_window = [
                (cpos, entry) for cpos, entry in enumerate(cleared)
                if cpos not in used_cleared
                and _in_window(entry["gl_date"], bank_date)]
            if in_window:
                if bank_date is not None:
                    in_window.sort(key=lambda ce: (
                        ce[1]["gl_date"] is None,
                        abs((bank_date - ce[1]["gl_date"]).days)
                        if ce[1]["gl_date"] else 0))
                cpos, cleared_entry = in_window[0]
                used_cleared.add(cpos)

        for c in combo:
            used_gl.add(c[0])
        gl_rows = [c[1] for c in combo]
        confidence, confidence_reason = _confidence(
            bank_row, bank_date, combo, cleared_entry)
        evidence = _evidence(bank_amount, combo, cleared_entry)

        if cleared_entry is not None:
            cleared_row = dict(cleared_entry["gl"])
            bank_when = _date_text(cleared_entry["bank_date"])
            if bank_when:
                cleared_row["cleared_bank_date"] = bank_when
            if cleared_entry["bank_description"]:
                cleared_row["cleared_bank_description"] = (
                    cleared_entry["bank_description"])
            total = round(bank_amount + cleared_entry["gl_amount"], 2)
            suggestions.append({
                "kind": "split",
                "bank": bank_row,
                "gl_rows": gl_rows,
                "cleared_rows": [cleared_row],
                "total": total,
                "bank_amount": bank_amount,
                "in_transit": bank_amount,
                "message": _split_message(bank_row, bank_amount,
                                          bank_date, combo,
                                          cleared_entry),
                "confidence": confidence,
                "confidence_reason": confidence_reason,
                "why": _why("split"),
                "evidence": evidence,
            })
        else:
            suggestions.append({
                "kind": "full",
                "bank": bank_row,
                "gl_rows": gl_rows,
                "cleared_rows": [],
                "total": bank_amount,
                "bank_amount": bank_amount,
                "in_transit": bank_amount,
                "message": _full_message(bank_row, bank_amount,
                                         bank_date, combo),
                "confidence": confidence,
                "confidence_reason": confidence_reason,
                "why": _why("full"),
                "evidence": evidence,
            })

    return suggestions


def decision_log_row(suggestion, confirmed, when=None, who="You"):
    """Build one audit-trail row for a bundle decision.

    The app keeps these rows in session state and offers
    them as a CSV download (bundle_decisions.csv). `who`
    defaults to "You" - the app has no login, so the
    honest record is that the person using the app
    decided. `when` may be a datetime, a date, or text;
    the current time is used when it is not given.
    """
    if when is None:
        stamp = datetime.now().isoformat(timespec="seconds")
    elif isinstance(when, (datetime, date)):
        stamp = when.isoformat()
    else:
        stamp = str(when)
    bank = suggestion.get("bank") or {}
    evidence = suggestion.get("evidence") or {}

    def _part_text(row):
        return "%s %s (%s)" % (
            _label(row),
            _money(_num(_pick(row, _AMOUNT_NAMES))),
            _date_text(_date(_pick(row, _DATE_NAMES))) or "no date")

    cleared_text = ""
    if suggestion.get("cleared_rows"):
        cleared_text = "; ".join(
            "%s, cleared on bank line dated %s" % (
                _part_text(r),
                r.get("cleared_bank_date") or "unknown")
            for r in suggestion["cleared_rows"])
    return {
        "timestamp": stamp,
        "decided_by": who,
        "decision": ("Confirmed bundle" if confirmed
                     else "Not a bundle"),
        "kind": suggestion.get("kind"),
        "confidence": suggestion.get("confidence"),
        "bank_date": _date_text(_date(_pick(bank, _DATE_NAMES))),
        "bank_description": _label(bank) if bank else "",
        "bank_amount": suggestion.get("bank_amount"),
        "parts": "; ".join(
            _part_text(r) for r in suggestion.get("gl_rows") or []),
        "cleared_separately": cleared_text,
        "total": suggestion.get("total"),
        "in_transit": suggestion.get("in_transit"),
        "evidence": evidence.get("arithmetic"),
        "message": suggestion.get("message"),
    }

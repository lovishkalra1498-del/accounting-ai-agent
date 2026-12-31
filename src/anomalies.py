"""Anomaly Radar - rules core (v56, firm-grade layer).

The third pair of eyes. The preparer agent does the work;
the Reviewer Agent (src/reviewer.py) re-checks finished
work line by line. The Radar hunts a different thing:
PATTERNS no single line shows - amounts that look
manufactured, postings on days nobody works, bills kept
just under an approval limit, a vendor suddenly charging
far more than that same vendor ever has, and a set of
amounts whose first digits drift away from the pattern
natural bookkeeping data follows (Benford's Law).

Plain deterministic rules, exactly like the Reviewer:
free, instant, no AI calls, and it never hallucinates a
number. It only FLAGS - it never changes, blocks, or
posts anything. The accountant decides what a pattern
means; plenty of flagged items will be perfectly innocent
(a round rent payment, a Saturday card charge).

FIRM-GRADE LAYER (the Deloitte-standard bar):
- EVIDENCE on every finding: the exact records and
  numbers behind the flag, so an accountant never has to
  take a flag on faith.
- ATTENTION (confidence/severity) on every finding: a
  score from 0 to 100 and a High / Medium / Low label,
  from the documented rule under ATTENTION RULE below.
  scan_transactions returns findings sorted
  highest-attention first.
- WHY THIS MATTERS on every finding: one plain-English
  sentence a non-accountant business owner understands.
- Reviewed-state and run-log helpers (finding_key,
  annotate_reviewed, open_problems, counts_by_check,
  run_summary, findings_to_csv) so the UI can track
  which problem flags a human has reviewed, gate the
  close on unreviewed problem flags, and export the
  findings as a CSV audit artifact.

ATTENTION RULE (documented, explainable - no black box):
Every finding starts from a base score for its check,
then earns documented bonuses; the total is capped at
100. Score >= 70 is High attention, 40-69 Medium,
under 40 Low.
- Just under a limit (problem), base 70: the closer the
  amount sits to the limit, the more deliberate it
  looks - within 1% below the limit +20, within 2.5%
  +10; an amount of $1,000 or more +10 (bigger money,
  bigger stakes).
- Vendor spike (problem), base 55: the further above
  the vendor's own median, the stronger - 5x or more
  +25, 4x or more +15, over 3x +5; amount $10,000 or
  more +10, $1,000 or more +5.
- Round amount at or above $10,000 (problem), base 50:
  $50,000 or more +25, $25,000 or more +15, $10,000
  or more +5.
- Round amount under $10,000 (note), base 20:
  $1,000 or more +5.
- Weekend posting (note), base 15.
- Benford's Law drift (note), base 30: the further the
  first-digit mix strays - average gap at least twice
  the yardstick +20, at least 1.5x +10.
- Benford skipped (note), score 5: informational only.
- Repeat pattern: when the same check flags the same
  vendor 3 or more times in one scan, each of those
  findings earns +10 and its evidence says so - a
  pattern that repeats is not a one-off.

Records are dicts with flexible column names, matched the
way reviewer.py matches them:
    date:   "date" / "invoice_date" / "bill_date" /
            "payment_date" - a date, a datetime, or text
            like "2026-11-03" or "11/03/2026"
    vendor: "vendor" / "party" / "name" / "description"
    amount: "amount" / "invoice_amount" / "total"
Amounts are checked by absolute value (bank lines show
money out as negative; the pattern is the same). Records
whose amount cannot be read are skipped silently - the
Reviewer already flags unreadable data; the Radar only
reads patterns in usable numbers.

Checks:
- Round amounts: an amount that is an exact whole
  hundred ($500.00, $1,000.00) is a note; at or above
  $10,000 a round amount is a problem - the bigger the
  round number, the less likely it is a coincidence.
- Weekend postings: a date that falls on a Saturday or
  Sunday is a note.
- Just under a limit: an amount within 5% BELOW an
  approval limit (default limits $500 and $1,000, so
  $475.00-$499.99 and $950.00-$999.99) is a problem -
  amounts kept just under a limit are the classic way to
  slip past an approval step. The limits are a parameter
  (scan_transactions(records, limits=(...))) so a firm
  can set its own.
- Vendor spike: a vendor with at least 4 records whose
  amount is more than 3 times that vendor's own median
  amount is a problem, with both numbers in the message.
  The minimum count keeps one-off vendors (a single big
  first bill) from false-flagging.
- Benford's Law: in natural sets of amounts, about 30%
  start with the digit 1 and only about 5% with 9. With
  at least 30 usable amounts, the Radar compares the
  first-digit mix against Benford's expected mix using
  the mean absolute deviation (MAD) - the average gap
  between the real and expected share of each digit.
  Above 0.012 (the "nonconformity" yardstick used in
  Benford auditing practice) the set is flagged as a
  note. With fewer than 30 amounts the check returns a
  note saying there is not enough data to mean anything.

Every function returns a list of findings:
    {"level": "problem" | "note",
     "check": <check name>, "message": str,
     "evidence": str, "why": str,
     "attention": "High" | "Medium" | "Low",
     "score": int, "vendor": str | None}
An empty list means the radar found nothing to flag.
"""

import csv
import hashlib
import io
import math
import statistics
from datetime import date, datetime

ROUND_PROBLEM_AT = 10000.0   # round amount >= this = problem
DEFAULT_LIMITS = (500.0, 1000.0)
LIMIT_BAND = 0.05            # within 5% below a limit
SPIKE_MULTIPLE = 3.0         # > 3x the vendor's own median
SPIKE_MIN_COUNT = 4          # vendor needs >= this many records
BENFORD_MIN = 30             # amounts needed before Benford means anything
BENFORD_MAD_FLAG = 0.012     # MAD above this = nonconformity yardstick
REPEAT_MIN = 3               # same check + vendor >= this = repeat pattern
REPEAT_BONUS = 10            # attention bonus for a repeating pattern

# Plain-English "why this matters" - one sentence per
# check, written for a business owner, not an accountant.
WHY_JUST_UNDER_LIMIT = (
    "Approval limits exist so a second person checks "
    "bigger spending; a bill kept just under the limit "
    "skips that check completely, which is exactly where "
    "split or unauthorised purchases hide.")
WHY_VENDOR_SPIKE = (
    "A supplier who suddenly charges far more than their "
    "own usual amount may have raised prices without "
    "agreement, billed twice, or sent an invoice that "
    "should be questioned before it is paid.")
WHY_ROUND_PROBLEM = (
    "Real invoices for large amounts almost never come "
    "to an exact round figure, so a big round amount can "
    "be an estimate, a duplicate, or a payment with no "
    "real invoice behind it.")
WHY_ROUND_NOTE = (
    "Round amounts are often innocent - rent and "
    "retainers - but invented figures are usually round "
    "too, so they are worth one glance.")
WHY_WEEKEND = (
    "Most bookkeeping is posted on workdays, so a "
    "weekend posting can be a rushed or backdated entry "
    "that nobody reviewed.")
WHY_BENFORD = (
    "In honest books the first digits of amounts follow "
    "a predictable mix; when the mix drifts, amounts may "
    "have been invented, rounded, or deliberately kept "
    "under a threshold.")
WHY_BENFORD_SKIPPED = (
    "With too few amounts this check cannot tell a "
    "healthy first-digit mix from a strange one, so it "
    "reports that it skipped rather than guess.")

_DATE_FORMATS = ("%Y-%m-%d", "%m/%d/%Y", "%Y/%m/%d",
                 "%b %d, %Y", "%B %d, %Y", "%d %b %Y")


def _num(value):
    """Best-effort float; None when the value is unusable.
    (Same helper shape as reviewer.py.)"""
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


def _pick_num(row, names):
    for name in names:
        if name in row and row.get(name) not in (None, ""):
            return _num(row.get(name))
    return None


def _pick_text(row, names):
    for name in names:
        if name in row and row.get(name) not in (None, ""):
            text = str(row.get(name)).strip()
            if text and text.lower() != "nan":
                return text
    return None


def _money(x):
    return "$" + format(round(float(x), 2), ",.2f")


def _parse_date(value):
    """Best-effort date; None when unusable. Accepts date /
    datetime objects (pandas Timestamps included) and the
    common text formats in _DATE_FORMATS."""
    if value is None or value != value:  # NaN / NaT
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text or text.lower() in ("nan", "nat", "none"):
        return None
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        return None


def _record(row):
    """Normalise one record dict to
    (label, amount_abs, parsed_date). amount_abs is None
    when the amount cannot be read."""
    amount = _pick_num(row, ["amount", "invoice_amount", "total"])
    name = _pick_text(row, ["vendor", "party", "name", "description"])
    date_names = ["date", "invoice_date", "bill_date", "payment_date"]
    raw_date = None
    for name_key in date_names:
        if name_key in row and row.get(name_key) not in (None, ""):
            raw_date = row.get(name_key)
            break
    when = _parse_date(raw_date)
    label = name or "A transaction"
    if when is not None:
        label += " on " + when.isoformat()
    return label, (abs(amount) if amount is not None else None), when


def _vendor_of(row):
    return _pick_text(row, ["vendor", "party", "name", "description"])


def _attention(score):
    """The documented label for an attention score."""
    if score >= 70:
        return "High"
    if score >= 40:
        return "Medium"
    return "Low"


def _finding(level, check, message, evidence, why, score,
             vendor=None):
    """Assemble one finding in the firm-grade shape."""
    score = max(0, min(100, int(round(score))))
    return {
        "level": level,
        "check": check,
        "message": message,
        "evidence": evidence,
        "why": why,
        "attention": _attention(score),
        "score": score,
        "vendor": vendor,
    }


def _record_evidence(name, when, amount):
    """The record itself, as evidence text."""
    parts = []
    if name:
        parts.append(name)
    if when is not None:
        parts.append(when.isoformat())
    parts.append(_money(amount))
    return "The record itself: " + ", ".join(parts) + "."


# ------------------------------------------------------------------
# Per-record checks: round amounts, weekend postings,
# just-under-limit amounts
# ------------------------------------------------------------------

def check_round_amounts(records):
    """Exact whole-hundred amounts. Note, or a problem at
    or above $10,000."""
    findings = []
    for row in records or []:
        label, amount, when = _record(row)
        if amount is None or amount < 100.0:
            continue
        if abs(amount / 100.0 - round(amount / 100.0)) > 1e-9:
            continue
        name = _vendor_of(row)
        evidence = (
            _record_evidence(name, when, amount)
            + " The amount is an exact multiple of $100.00 "
              "with no cents - a figure a person picks, "
              "rarely one a till or an invoice produces.")
        if amount >= ROUND_PROBLEM_AT:
            score = 50
            if amount >= 50000.0:
                score += 25
            elif amount >= 25000.0:
                score += 15
            else:
                score += 5
            findings.append(_finding(
                "problem", "round_amount",
                "%s: %s is a large, perfectly round amount "
                "- real bills and charges almost never land "
                "on an exact round number this big; worth "
                "checking what it is for."
                % (label, _money(amount)),
                evidence, WHY_ROUND_PROBLEM, score,
                vendor=name))
        else:
            score = 20 + (5 if amount >= 1000.0 else 0)
            findings.append(_finding(
                "note", "round_amount",
                "%s: %s is a perfectly round amount - "
                "often innocent (rent, a retainer), but "
                "round numbers are worth a glance."
                % (label, _money(amount)),
                evidence, WHY_ROUND_NOTE, score,
                vendor=name))
    return findings


def check_weekend_postings(records):
    """Dates that fall on a Saturday or Sunday."""
    findings = []
    for row in records or []:
        label, amount, when = _record(row)
        if amount is None or when is None:
            continue
        if when.weekday() >= 5:
            name = _vendor_of(row)
            evidence = (
                _record_evidence(name, when, amount)
                + " The date is a %s - a weekend day."
                % when.strftime("%A"))
            findings.append(_finding(
                "note", "weekend_posting",
                "%s: %s was posted on a %s - most "
                "businesses post on weekdays, so a "
                "weekend posting is worth a glance."
                % (label, _money(amount),
                   when.strftime("%A")),
                evidence, WHY_WEEKEND, 15, vendor=name))
    return findings


def check_just_under_limit(records, limits=DEFAULT_LIMITS):
    """Amounts within 5% below an approval limit."""
    findings = []
    ordered = sorted(limits or ())
    for row in records or []:
        label, amount, when = _record(row)
        if amount is None:
            continue
        for limit in ordered:
            if limit * (1.0 - LIMIT_BAND) <= amount < limit:
                gap = limit - amount
                gap_pct = gap / limit * 100.0
                if gap_pct < 0.01:
                    gap_text = "under 0.01%"
                else:
                    gap_text = "%.2f%%" % gap_pct
                evidence = (
                    "Amount %s against an approval limit "
                    "of %s: the gap below the limit is "
                    "only %s (%s below it). Every amount "
                    "from %s up to %s stays under this "
                    "limit and needs no approval."
                    % (_money(amount), _money(limit),
                       _money(gap), gap_text,
                       _money(limit * (1.0 - LIMIT_BAND)),
                       _money(limit)))
                score = 70
                if gap_pct <= 1.0:
                    score += 20
                elif gap_pct <= 2.5:
                    score += 10
                if amount >= 1000.0:
                    score += 10
                findings.append(_finding(
                    "problem", "just_under_limit",
                    "%s: %s sits just under the %s "
                    "approval limit (within 5%% below "
                    "it) - amounts kept just under a "
                    "limit can be a way to skip an "
                    "approval step; please check."
                    % (label, _money(amount), _money(limit)),
                    evidence, WHY_JUST_UNDER_LIMIT, score,
                    vendor=_vendor_of(row)))
                break
    return findings


# ------------------------------------------------------------------
# Vendor spike: one vendor charging far above their own norm
# ------------------------------------------------------------------

def check_vendor_spikes(records, multiple=SPIKE_MULTIPLE,
                        min_count=SPIKE_MIN_COUNT):
    """An amount more than `multiple` times the vendor's
    own median amount. The vendor needs at least
    `min_count` usable records, so one-off vendors never
    flag."""
    by_vendor = {}
    for row in records or []:
        name = _pick_text(row, ["vendor", "party", "name"])
        amount = _pick_num(row, ["amount", "invoice_amount", "total"])
        if not name or amount is None:
            continue
        by_vendor.setdefault(name.strip().lower(), []).append(
            (name, row, abs(amount)))
    findings = []
    for key in sorted(by_vendor):
        rows = by_vendor[key]
        if len(rows) < min_count:
            continue
        median = statistics.median([amt for _n, _r, amt in rows])
        if median <= 0:
            continue
        for name, row, amount in rows:
            if amount > multiple * median:
                label, _a, _w = _record(row)
                ratio = amount / median
                others = [amt for _n, _r, amt in rows
                          if amt != amount]
                if others:
                    range_text = (
                        "the vendor's other records run "
                        "from %s to %s"
                        % (_money(min(others)),
                           _money(max(others))))
                else:
                    range_text = (
                        "every other record sits at the "
                        "median")
                evidence = (
                    "%s has %d usable records. Median "
                    "(typical) amount %s; %s. This record "
                    "is %s - %.1fx the median."
                    % (name, len(rows), _money(median),
                       range_text, _money(amount), ratio))
                score = 55
                if ratio >= 5.0:
                    score += 25
                elif ratio >= 4.0:
                    score += 15
                else:
                    score += 5
                if amount >= 10000.0:
                    score += 10
                elif amount >= 1000.0:
                    score += 5
                findings.append(_finding(
                    "problem", "vendor_spike",
                    "%s: %s - %s's typical (median) "
                    "amount across %d records is %s, so "
                    "this one is more than %gx their "
                    "usual amount; worth checking."
                    % (label, _money(amount), name,
                       len(rows), _money(median), multiple),
                    evidence, WHY_VENDOR_SPIKE, score,
                    vendor=name))
    return findings


# ------------------------------------------------------------------
# Benford's Law: first-digit mix of the whole set
# ------------------------------------------------------------------

def _first_digit(x):
    x = abs(float(x))
    if x == 0:
        return None
    return int(x // (10 ** math.floor(math.log10(x))))


def check_benford(amounts):
    """Compare the first-digit mix of `amounts` (raw
    numbers or numeric text) with Benford's expected mix.
    Returns the not-enough-data note below BENFORD_MIN
    usable amounts, a note when the mix strays too far,
    and nothing when the mix conforms."""
    digits = []
    for value in amounts or []:
        amount = _num(value)
        if amount is None:
            continue
        digit = _first_digit(amount)
        if digit is not None:
            digits.append(digit)
    n = len(digits)
    if n < BENFORD_MIN:
        return [_finding(
            "note", "benford",
            "Benford's Law check skipped: it needs at "
            "least %d amounts to mean anything, and "
            "this set has %d." % (BENFORD_MIN, n),
            "Only %d usable amount(s) in this set; the "
            "check needs at least %d before the "
            "first-digit mix means anything."
            % (n, BENFORD_MIN),
            WHY_BENFORD_SKIPPED, 5)]
    observed = [digits.count(d) / float(n) for d in range(1, 10)]
    expected = [math.log10(1.0 + 1.0 / d) for d in range(1, 10)]
    mad = sum(abs(o - e) for o, e in zip(observed, expected)) / 9.0
    if mad > BENFORD_MAD_FLAG:
        worst_order = sorted(
            range(9),
            key=lambda i: abs(observed[i] - expected[i]),
            reverse=True)
        worst = worst_order[0]
        mix = "; ".join(
            "digit %d: %.0f%% seen vs %.0f%% expected"
            % (i + 1, observed[i] * 100.0,
               expected[i] * 100.0)
            for i in worst_order[:3])
        evidence = (
            "%d amounts analysed. First-digit mix, "
            "worst digits first - %s. The average gap "
            "across all nine digits (MAD) is %.1f%% "
            "against the %.1f%% yardstick."
            % (n, mix, mad * 100.0,
               BENFORD_MAD_FLAG * 100.0))
        score = 30
        if mad >= 2.0 * BENFORD_MAD_FLAG:
            score += 20
        elif mad >= 1.5 * BENFORD_MAD_FLAG:
            score += 10
        return [_finding(
            "note", "benford",
            "Benford's Law: in natural bookkeeping data "
            "about 30%% of amounts start with 1 and only "
            "about 5%% with 9. Across these %d amounts "
            "the first digits stray further from that "
            "pattern than chance explains (average gap "
            "%.1f%% against the %.1f%% yardstick; digit "
            "%d is the furthest off - %.0f%% of amounts "
            "start with it, against about %.0f%% "
            "expected). Not proof of anything - but "
            "worth a look at what is driving it."
            % (n, mad * 100.0, BENFORD_MAD_FLAG * 100.0,
               worst + 1, observed[worst] * 100.0,
               expected[worst] * 100.0),
            evidence, WHY_BENFORD, score)]
    return []


# ------------------------------------------------------------------
# The whole scan
# ------------------------------------------------------------------

_CHECK_LABELS = {
    "just_under_limit": "just-under-limit",
    "vendor_spike": "vendor-spike",
    "round_amount": "round-amount",
    "weekend_posting": "weekend-posting",
    "benford": "Benford",
}


def _apply_repeat_pattern(findings):
    """Repeat-pattern bonus, in place: when the same
    check flags the same vendor REPEAT_MIN or more times
    in one scan, each of those findings earns
    REPEAT_BONUS points and its evidence says so."""
    counts = {}
    for f in findings:
        vendor = (f.get("vendor") or "").strip().lower()
        if not vendor:
            continue
        key = (f.get("check"), vendor)
        counts[key] = counts.get(key, 0) + 1
    for f in findings:
        vendor = (f.get("vendor") or "").strip().lower()
        if not vendor:
            continue
        n = counts.get((f.get("check"), vendor), 0)
        if n >= REPEAT_MIN:
            f["score"] = max(0, min(100, f["score"]
                                    + REPEAT_BONUS))
            f["attention"] = _attention(f["score"])
            f["evidence"] += (
                " This is one of %d %s flags for %s in "
                "this set - a pattern that repeats, not "
                "a one-off."
                % (n, _CHECK_LABELS.get(f.get("check"),
                                         "similar"),
                   f.get("vendor")))


def scan_transactions(records, limits=DEFAULT_LIMITS,
                      spike_multiple=SPIKE_MULTIPLE,
                      spike_min_count=SPIKE_MIN_COUNT):
    """Run every radar check over a set of transaction
    records and return all findings - sorted
    highest-attention first - with evidence, a
    plain-English why, and an attention score and label
    on every finding."""
    records = list(records or [])
    findings = []
    findings += check_just_under_limit(records, limits=limits)
    findings += check_vendor_spikes(
        records, multiple=spike_multiple,
        min_count=spike_min_count)
    findings += check_round_amounts(records)
    findings += check_weekend_postings(records)
    amounts = []
    for row in records:
        amount = _pick_num(row, ["amount", "invoice_amount", "total"])
        if amount is not None:
            amounts.append(amount)
    findings += check_benford(amounts)
    _apply_repeat_pattern(findings)
    findings.sort(key=lambda f: -f["score"])
    return findings


def summarize(findings):
    """(problems, notes) counts for a findings header.
    (Same helper shape as reviewer.py.)"""
    problems = sum(1 for f in findings if f.get("level") == "problem")
    notes = sum(1 for f in findings if f.get("level") == "note")
    return problems, notes


# ------------------------------------------------------------------
# Firm-grade workflow helpers: reviewed state, close
# gate, run log, and the CSV audit artifact. All pure -
# the UI keeps the state; these do the arithmetic.
# ------------------------------------------------------------------

def finding_key(finding):
    """A stable short key for one finding, so the UI can
    remember its reviewed state across reruns. Built
    from the check name and the message, which together
    name the exact record and rule that fired."""
    raw = "%s|%s" % (finding.get("check", ""),
                      finding.get("message", ""))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def annotate_reviewed(findings, reviewed_keys):
    """Copies of the findings, each with a "reviewed"
    flag: True when its key is in reviewed_keys.
    Problem findings only can be reviewed; notes always
    come back reviewed=False - they never gate."""
    reviewed_keys = set(reviewed_keys or ())
    out = []
    for f in findings or []:
        g = dict(f)
        g["reviewed"] = bool(
            f.get("level") == "problem"
            and finding_key(f) in reviewed_keys)
        out.append(g)
    return out


def open_problems(findings, reviewed_keys):
    """How many PROBLEM findings are still unreviewed -
    the close-gate number. Notes never count."""
    reviewed_keys = set(reviewed_keys or ())
    return sum(
        1 for f in findings or []
        if f.get("level") == "problem"
        and finding_key(f) not in reviewed_keys)


def counts_by_check(findings):
    """{check name: count} for a run-log summary."""
    out = {}
    for f in findings or []:
        name = f.get("check", "unknown")
        out[name] = out.get(name, 0) + 1
    return out


def run_summary(page, findings, timestamp):
    """One radar run-log entry: where it ran, when, and
    what it found (totals plus counts by check)."""
    problems, notes = summarize(findings)
    return {
        "page": page,
        "timestamp": timestamp,
        "problems": problems,
        "notes": notes,
        "by_check": counts_by_check(findings),
    }


def findings_to_csv(findings, reviewed_keys=None):
    """The findings of one run as CSV text - the audit
    artifact a firm keeps with the close file. One row
    per finding, highest attention first (the order the
    findings are given in)."""
    reviewed_keys = set(reviewed_keys or ())
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["check", "level", "attention", "score",
                     "vendor", "message", "evidence",
                     "why_it_matters", "reviewed"])
    for f in findings or []:
        if f.get("level") == "problem":
            reviewed = ("yes" if finding_key(f) in reviewed_keys
                        else "no")
        else:
            reviewed = "n/a"
        writer.writerow([
            f.get("check", ""), f.get("level", ""),
            f.get("attention", ""), f.get("score", ""),
            f.get("vendor") or "", f.get("message", ""),
            f.get("evidence", ""), f.get("why", ""),
            reviewed])
    return buf.getvalue()

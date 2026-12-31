# v60: Cash-Flow Lookahead - src/cashflow.py
#
# A planning projection, built ONLY from data the app
# already holds (AP/AR open items, the recurring list,
# the saved payroll ledger) plus rows the user adds by
# hand on the page. Pure python, no imports beyond the
# standard library, so it can be unit-tested offline.
#
# Every amount is carried as integer cents from the
# moment it is parsed, so the projection re-adds to
# the cent - no float drift. Events keep the date they
# were given: an event dated on a Saturday lands on
# that Saturday. There is NO business-day shifting -
# the projection shows the dates the user and the
# data supplied, and the README says so.
#
# Nothing here posts, pays or changes anything. It
# only projects and flags; the accountant decides.

from datetime import date, datetime, timedelta

__all__ = [
    "parse_amount_cents",
    "parse_day",
    "fmt_money",
    "events_from_open_items",
    "events_from_recurring",
    "events_from_payroll",
    "events_from_manual",
    "project",
    "review_projection",
    "buckets_csv",
]

_DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%m/%d/%Y",
    "%m-%d-%Y",
    "%b %d, %Y",
    "%B %d, %Y",
    "%d %b %Y",
    "%Y-%m-%d %H:%M:%S",
)


def parse_amount_cents(value):
    """Parse a money value into integer cents.

    Accepts ints, floats and strings like '1,234.56',
    '$1,234.56' and '(250.00)' (accounting negative).
    Returns None when the value cannot be read - the
    caller counts those rows as skipped, mirroring the
    app's skip-and-warn pattern.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            return int(round(float(value) * 100))
        except (ValueError, OverflowError):
            return None
    text = str(value).strip()
    if not text or text.lower() in ("nan", "nat", "none", "-"):
        return None
    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative = True
        text = text[1:-1]
    text = text.replace("$", "").replace(",", "").strip()
    if text.startswith("+"):
        text = text[1:]
    if text.startswith("-"):
        negative = True
        text = text[1:]
    if not text:
        return None
    try:
        cents = int(round(float(text) * 100))
    except ValueError:
        return None
    return -cents if negative else cents


def parse_day(value):
    """Parse a date value into a datetime.date.

    Accepts date/datetime objects (including pandas
    Timestamps, which are datetime subclasses) and
    strings in the formats the app's files use.
    Returns None when the value cannot be read.
    """
    if value is None or value != value:  # NaN / NaT
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text or text.lower() in ("nat", "nan", "none"):
        return None
    # ISO strings with a time part: keep the date part.
    if "T" in text:
        text = text.split("T", 1)[0]
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def fmt_money(cents):
    """Format integer cents as $1,234.56 / -$1,234.56."""
    cents = int(cents)
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return "%s$%s.%02d" % (sign, format(cents // 100, ","), cents % 100)


def _event(day, cents, label, source):
    return {
        "date": day,
        "amount_cents": int(cents),
        "label": str(label or "").strip(),
        "source": str(source),
    }


def _pick(row, names):
    """First present, non-None value among name variants."""
    for name in names:
        if name in row and row[name] is not None:
            return row[name]
    return None


def events_from_open_items(rows, kind, terms_days, start):
    """Events from AP/AR open items.

    rows: dicts with date / party / invoice_no /
    remaining (the AP/AR 'open' frame shape; 'amount'
    is accepted when 'remaining' is absent).
    kind: 'in' (money owed to the business - AR) or
    'out' (money the business owes - AP). The AP/AR
    session result does not record which side ran, so
    the page asks the user - this function never
    guesses.
    Expected date = the item's date + terms_days (the
    payment-terms assumption the user picked). An item
    whose expected date is already past is overdue and
    is placed on the start date - expected now.
    Rows with an unreadable date or amount are skipped
    and counted. Non-positive amounts are settled, not
    events, and are not counted as skipped.
    Returns (events, skipped).
    """
    if kind not in ("in", "out"):
        raise ValueError("kind must be 'in' or 'out'")
    sign = 1 if kind == "in" else -1
    source = "AR open items" if kind == "in" else "AP open items"
    events, skipped = [], 0
    for row in rows or []:
        cents = parse_amount_cents(
            _pick(row, ("remaining", "amount", "invoice_amount")))
        day = parse_day(_pick(row, ("date", "invoice_date")))
        if cents is None or day is None:
            skipped += 1
            continue
        if cents <= 0:
            continue
        expected = day + timedelta(days=int(terms_days))
        if expected < start:
            expected = start
        party = str(_pick(row, ("party", "vendor", "name")) or "").strip()
        inv = str(_pick(row, ("invoice_no", "invoice")) or "").strip()
        label = party or "Open item"
        if inv:
            label = (label + " " + inv).strip()
        events.append(_event(expected, sign * cents, label, source))
    return events, skipped


def events_from_recurring(rows, start, horizon_days):
    """Monthly outflow events from the recurring list.

    rows: dicts with item / monthly_amount (the
    data/recurring.csv shape). Each item lands on the
    1st of each month inside the window - the file
    carries no day of month, and the page says this
    assumption out loud. Amounts are outflows (the
    recurring list is expense-side journals).
    Rows with an unreadable amount are skipped and
    counted. Returns (events, skipped).
    """
    end = start + timedelta(days=int(horizon_days))
    events, skipped = [], 0
    for row in rows or []:
        cents = parse_amount_cents(
            _pick(row, ("monthly_amount", "amount")))
        if cents is None:
            skipped += 1
            continue
        if cents <= 0:
            continue
        label = str(_pick(row, ("item", "description")) or "").strip()
        label = label or "Recurring item"
        day = date(start.year, start.month, 1)
        if day < start:
            day = _next_month(day)
        while day < end:
            events.append(
                _event(day, -cents, label, "Recurring list"))
            day = _next_month(day)
    return events, skipped


def _next_month(day):
    if day.month == 12:
        return date(day.year + 1, 1, 1)
    return date(day.year, day.month + 1, 1)


def events_from_payroll(rows, start, horizon_days, interval_days):
    """Payroll outflow events estimated from the ledger.

    rows: dicts with pay_date / net (the payroll
    ledger shape; 'date' is accepted for pay_date).
    One pay run = every row sharing a pay date; the
    run's cost is the sum of its net pay. The estimate
    is the average run cost, repeated every
    interval_days (the pay frequency the user picks),
    starting one interval after the last pay date in
    the ledger (or one interval after the start date
    when no usable pay date exists).
    Rows with an unreadable date or net are skipped
    and counted.
    Returns (events, skipped, stats) where stats =
    {'runs': int, 'average_cents': int,
     'last_pay_date': date or None}.
    """
    interval = int(interval_days)
    if interval <= 0:
        raise ValueError("interval_days must be positive")
    end = start + timedelta(days=int(horizon_days))
    by_date = {}
    skipped = 0
    for row in rows or []:
        day = parse_day(_pick(row, ("pay_date", "date")))
        cents = parse_amount_cents(_pick(row, ("net", "net_pay")))
        if day is None or cents is None:
            skipped += 1
            continue
        by_date[day] = by_date.get(day, 0) + cents
    stats = {"runs": 0, "average_cents": 0, "last_pay_date": None}
    if not by_date:
        return [], skipped, stats
    runs = len(by_date)
    average = int(round(sum(by_date.values()) / float(runs)))
    last = max(by_date)
    stats = {"runs": runs, "average_cents": average,
             "last_pay_date": last}
    events = []
    if average > 0:
        day = last + timedelta(days=interval)
        if day < start:
            # The pattern is stale (last pay date long
            # past): restart it one interval out from
            # the start date rather than back-filling
            # paydays that never happened.
            day = start + timedelta(days=interval)
        while day < end:
            events.append(_event(
                day, -average, "Payroll (average net pay)",
                "Payroll ledger"))
            day = day + timedelta(days=interval)
    return events, skipped, stats


def events_from_manual(rows):
    """Events from the page's hand-added rows.

    rows: dicts with kind/type ('In' or 'Out'),
    description, amount, date. The amount is a
    magnitude; the kind sets the direction. A row
    with some content but an unreadable date or
    amount is skipped and counted; a fully blank row
    is ignored silently (it is the editor's empty
    spare row, not data).
    Returns (events, skipped).
    """
    events, skipped = [], 0
    for row in rows or []:
        kind_raw = _pick(row, ("kind", "type", "direction"))
        label = str(
            _pick(row, ("description", "label", "name")) or "").strip()
        amount_raw = _pick(row, ("amount",))
        day_raw = _pick(row, ("date", "expected_date"))
        blank = (
            (kind_raw is None or str(kind_raw).strip() == "")
            and not label
            and (amount_raw is None or str(amount_raw).strip() == "")
            and (day_raw is None or str(day_raw).strip() == ""))
        if blank:
            continue
        cents = parse_amount_cents(amount_raw)
        day = parse_day(day_raw)
        if cents is None or day is None:
            skipped += 1
            continue
        kind = str(kind_raw or "In").strip().lower()
        if kind in ("out", "outflow", "payment", "expense", "-"):
            cents = -abs(cents)
        else:
            cents = abs(cents)
        events.append(_event(
            day, cents, label or "Added by hand", "Added by hand"))
    return events, skipped


def project(opening_cents, events, start, horizon_days,
            cushion_cents=0):
    """Project the running balance day by day.

    The window is [start, start + horizon_days): a
    30-day lookahead covers the start date and the 29
    days after it. Events outside the window are
    counted, not used. All arithmetic is integer
    cents, exact to the cent.

    Returns a dict:
      opening_cents, closing_cents, start, end,
      horizon_days, total_in_cents, total_out_cents,
      daily:   [{date, balance_cents}] one per day,
      buckets: [{label, start, end, opening_cents,
                 inflows_cents, outflows_cents,
                 closing_cents}] in 7-day weeks,
      lowest:  {amount_cents, date} - the lowest
               end-of-day balance (the opening
               balance at the start date competes),
      flags:   [{kind, message}] plain-English
               warnings (negative / cushion),
      events_used, events_outside.
    """
    horizon_days = int(horizon_days)
    if horizon_days <= 0:
        raise ValueError("horizon_days must be positive")
    opening_cents = int(opening_cents)
    cushion_cents = int(cushion_cents or 0)
    end = start + timedelta(days=horizon_days)

    by_day = {}
    used = 0
    outside = 0
    total_in = 0
    total_out = 0
    for ev in events or []:
        day = ev["date"]
        cents = int(ev["amount_cents"])
        if day < start or day >= end:
            outside += 1
            continue
        by_day[day] = by_day.get(day, 0) + cents
        used += 1
        if cents >= 0:
            total_in += cents
        else:
            total_out += -cents

    daily = []
    balance = opening_cents
    lowest_amount = opening_cents
    lowest_date = start
    first_negative = None
    first_below_cushion = None
    for offset in range(horizon_days):
        day = start + timedelta(days=offset)
        balance += by_day.get(day, 0)
        daily.append({"date": day, "balance_cents": balance})
        if balance < lowest_amount:
            lowest_amount = balance
            lowest_date = day
        if balance < 0 and first_negative is None:
            first_negative = (day, balance)
        if (cushion_cents > 0 and balance < cushion_cents
                and first_below_cushion is None):
            first_below_cushion = (day, balance)

    buckets = []
    idx = 0
    week_no = 1
    while idx < horizon_days:
        span = daily[idx:idx + 7]
        b_open = (opening_cents if idx == 0
                  else buckets[-1]["closing_cents"])
        b_in = 0
        b_out = 0
        for offset in range(idx, min(idx + 7, horizon_days)):
            day = start + timedelta(days=offset)
            cents = by_day.get(day, 0)
            if cents >= 0:
                b_in += cents
            else:
                b_out += -cents
        buckets.append({
            "label": "Week " + str(week_no),
            "start": span[0]["date"],
            "end": span[-1]["date"],
            "opening_cents": b_open,
            "inflows_cents": b_in,
            "outflows_cents": b_out,
            "closing_cents": span[-1]["balance_cents"],
        })
        idx += 7
        week_no += 1

    flags = []
    if first_negative is not None:
        day, bal = first_negative
        flags.append({
            "kind": "negative",
            "message": (
                "On this projection the balance goes below "
                "zero: it first dips under $0.00 on "
                + day.isoformat() + " ("
                + fmt_money(bal) + ") and bottoms out at "
                + fmt_money(lowest_amount) + " on "
                + lowest_date.isoformat() + "."),
        })
    elif first_below_cushion is not None:
        day, bal = first_below_cushion
        flags.append({
            "kind": "cushion",
            "message": (
                "On this projection the balance falls "
                "below your " + fmt_money(cushion_cents)
                + " cushion: it first drops under it on "
                + day.isoformat() + " (" + fmt_money(bal)
                + ") and reaches its lowest point of "
                + fmt_money(lowest_amount) + " on "
                + lowest_date.isoformat() + "."),
        })

    return {
        "opening_cents": opening_cents,
        "closing_cents": balance,
        "start": start,
        "end": end - timedelta(days=1),
        "horizon_days": horizon_days,
        "total_in_cents": total_in,
        "total_out_cents": total_out,
        "daily": daily,
        "buckets": buckets,
        "lowest": {"amount_cents": lowest_amount,
                   "date": lowest_date},
        "flags": flags,
        "events_used": used,
        "events_outside": outside,
    }


def review_projection(opening_cents, events, projection,
                      skipped_count=0):
    """Reviewer-style re-check of a finished projection.

    Recomputes everything from the raw events - the
    projection dict is only trusted for its window -
    and returns findings in the Reviewer's shape:
    [{'level': 'problem'|'note', 'message': str}].
    An empty list means every number re-added clean.
    """
    findings = []
    start = projection["start"]
    horizon = projection["horizon_days"]
    end = start + timedelta(days=horizon)

    total = int(opening_cents)
    used = 0
    for ev in events or []:
        if start <= ev["date"] < end:
            total += int(ev["amount_cents"])
            used += 1
    if total != projection["closing_cents"]:
        findings.append({
            "level": "problem",
            "message": (
                "Projection does not re-add: opening "
                + fmt_money(opening_cents)
                + " plus the dated events comes to "
                + fmt_money(total)
                + ", but the projection shows a closing "
                "balance of "
                + fmt_money(projection["closing_cents"])
                + "."),
        })

    chain_ok = True
    prev_close = int(opening_cents)
    sum_in = 0
    sum_out = 0
    for bucket in projection["buckets"]:
        if bucket["opening_cents"] != prev_close:
            chain_ok = False
        if (bucket["opening_cents"] + bucket["inflows_cents"]
                - bucket["outflows_cents"]
                != bucket["closing_cents"]):
            chain_ok = False
        prev_close = bucket["closing_cents"]
        sum_in += bucket["inflows_cents"]
        sum_out += bucket["outflows_cents"]
    if prev_close != projection["closing_cents"]:
        chain_ok = False
    if (sum_in != projection["total_in_cents"]
            or sum_out != projection["total_out_cents"]):
        chain_ok = False
    if not chain_ok:
        findings.append({
            "level": "problem",
            "message": (
                "The weekly buckets do not re-add: a "
                "week's opening, inflows and outflows "
                "do not chain into the closing balance "
                "shown."),
        })

    if projection["daily"]:
        if (projection["daily"][-1]["balance_cents"]
                != projection["closing_cents"]):
            findings.append({
                "level": "problem",
                "message": (
                    "The day-by-day line does not end at "
                    "the closing balance shown."),
            })

    if skipped_count:
        findings.append({
            "level": "note",
            "message": (
                str(skipped_count)
                + " row(s) were skipped because their "
                "amount or date could not be read - they "
                "are not in this projection."),
        })
    if projection["events_outside"]:
        findings.append({
            "level": "note",
            "message": (
                str(projection["events_outside"])
                + " event(s) fall outside the "
                + str(horizon)
                + "-day window and are not in this "
                "projection."),
        })
    if used == 0:
        findings.append({
            "level": "note",
            "message": (
                "No dated events were included - this "
                "projection is the starting balance "
                "carried forward unchanged."),
        })
    return findings


def buckets_csv(projection):
    """The weekly-bucket table as CSV text."""
    lines = ["Week,Start,End,Opening,Inflows,Outflows,Closing"]
    for b in projection["buckets"]:
        lines.append(",".join([
            b["label"],
            b["start"].isoformat(),
            b["end"].isoformat(),
            "%.2f" % (b["opening_cents"] / 100.0),
            "%.2f" % (b["inflows_cents"] / 100.0),
            "%.2f" % (b["outflows_cents"] / 100.0),
            "%.2f" % (b["closing_cents"] / 100.0),
        ]))
    return "\n".join(lines) + "\n"

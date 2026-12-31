"""Payroll ledger + W-2 draft totals (v2.9, steps 3+4;
local_tax / pa_uc columns added in v3.5, the
employee_taxes column in v3.6).

Pure pandas logic, no Streamlit imports, so the ledger
math can be tested on its own. The calculator (v2.7
federal engine + v2.8 state engine) computes one
paycheck; this module is where a finished paycheck is
SAVED - one row per paycheck, grouped by employee - and
where a W-2 DRAFT is totalled from a year's saved rows.

Ledger columns:
    employee, pay_date (ISO, YYYY-MM-DD), state,
    gross, federal, ss_tax, medicare_tax,
    additional_medicare, state_tax, local_tax, pa_uc,
    employee_taxes, net

Schema history: local_tax (a user-entered local tax
rate applied to the gross, e.g. a PA local EIT) and
pa_uc (Pennsylvania's 0.07% employee unemployment
compensation contribution) were added in v3.5, just
before net. Ledgers saved before v3.5 do NOT have
these two columns - _clean() fills any missing money
column with 0.00 on load, so an old ledger CSV keeps
working unchanged, and its rows simply carry 0.00 for
the two new amounts.

employee_taxes was added in v3.6, after pa_uc: the
TOTAL of the paycheck's automatic employee-paid state
taxes from src/payroll_employee_taxes.py (disability
insurance, paid family & medical leave shares,
employee unemployment outside PA - e.g. CA SDI, the
two Washington lines). Only the total is stored; the
per-line detail is display-only, shown on the
paycheck breakdown at Calculate time. Ledgers saved
before v3.6 load with 0.00 for it, the same way.

None of these amounts feeds any W-2 box this module
drafts: local income tax withheld belongs in W-2
Box 19 (with the locality named in Box 20), which the
draft does not print - Box 19 is out of scope here -
the PA employee UC contribution is not a W-2 box at
all, and the employee_taxes items are typically
reported in W-2 Box 14, which the draft also does
not print. Boxes 1-6 and 16-17 are exactly as before.

Only the TAX amounts are stored. The W-2 wage boxes are
DERIVED in w2_totals(), never stored: Box 3 (Social
Security wages) is not the sum of the gross, because
once the year's wages reach the Social Security wage
base, later paychecks contribute $0 of SS wages - the
walk in w2_totals() reproduces that entry by entry.

Money is rounded HALF UP to whole cents (Decimal
quantize, ROUND_HALF_UP) - the same rounding rule as
src/payroll.py. A W-2 built from this module is a
DRAFT for review: the agent prepares and guides only;
it never logs into a government website and never
files anything.
"""
from decimal import Decimal, ROUND_HALF_UP

import pandas as pd

from src.payroll_tables import SOCIAL_SECURITY_WAGE_BASES

COLUMNS = [
    "employee", "pay_date", "state",
    "gross", "federal", "ss_tax", "medicare_tax",
    "additional_medicare", "state_tax",
    "local_tax", "pa_uc", "employee_taxes", "net",
]

MONEY_COLUMNS = [
    "gross", "federal", "ss_tax", "medicare_tax",
    "additional_medicare", "state_tax",
    "local_tax", "pa_uc", "employee_taxes", "net",
]


def _money(value):
    """Round half up to cents; return a float."""
    return float(
        Decimal(str(value)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP))


def empty_ledger():
    """An empty ledger frame with the ledger columns."""
    return pd.DataFrame(columns=COLUMNS)


def _clean(frame):
    """A copy of frame with exactly the ledger columns,
    money coerced to numbers (blanks/garbage -> 0.0) and
    every money value rounded half up to cents. Rows are
    kept in their original order - w2_totals() relies on
    stored order only as a tie-break within a pay date."""
    if frame is None or len(frame) == 0:
        return empty_ledger()
    out = pd.DataFrame(columns=COLUMNS)
    for col in COLUMNS:
        if col in frame.columns:
            out[col] = frame[col]
        elif col in MONEY_COLUMNS:
            out[col] = 0.0
        else:
            out[col] = ""
    for col in MONEY_COLUMNS:
        out[col] = (
            pd.to_numeric(out[col], errors="coerce")
            .fillna(0.0)
            .map(_money))
    for col in ("employee", "pay_date", "state"):
        out[col] = out[col].fillna("").astype(str)
    return out.reset_index(drop=True)


def append_entry(frame, entry):
    """Return a NEW ledger frame with one paycheck row
    appended. entry is a dict keyed by the ledger
    columns; missing money keys default to 0.0 and every
    money value is rounded half up to cents. The input
    frame is not modified."""
    base = _clean(frame)
    row = {}
    for col in COLUMNS:
        if col in MONEY_COLUMNS:
            row[col] = _money(entry.get(col, 0.0) or 0.0)
        else:
            row[col] = str(entry.get(col, "") or "")
    new_row = pd.DataFrame([row], columns=COLUMNS)
    if len(base) == 0:
        return new_row.reset_index(drop=True)
    return pd.concat(
        [base, new_row], ignore_index=True)[COLUMNS]


def employees(frame):
    """Sorted list of the employee names in the ledger."""
    base = _clean(frame)
    if len(base) == 0:
        return []
    names = [n for n in base["employee"].unique() if n]
    return sorted(names)


def entries_for(frame, employee):
    """The ledger rows for one employee, in stored
    order, as a new frame with the ledger columns."""
    base = _clean(frame)
    if len(base) == 0:
        return empty_ledger()
    mask = base["employee"] == str(employee)
    return base[mask].reset_index(drop=True)


def undo_last(frame, employee):
    """Return a NEW ledger frame with the employee's
    most recent entry removed - "most recent" means the
    last of that employee's rows in stored order (the
    ledger is append-only, so that is the latest saved
    run). Other employees' rows are untouched, and a
    frame without that employee comes back unchanged."""
    base = _clean(frame)
    if len(base) == 0:
        return base
    hits = base.index[base["employee"] == str(employee)]
    if len(hits) == 0:
        return base
    return base.drop(index=hits[-1]).reset_index(drop=True)


def w2_totals(frame, employee, year,
              wage_base=None):
    """Year-to-date totals for one employee, shaped as
    the boxes of a W-2 DRAFT:

      box1  wages, tips, other compensation
            = sum of gross for the year
      box2  federal income tax withheld
      box3  Social Security wages - derived by walking
            the year's entries in pay-date order; each
            entry contributes
            min(gross, max(0, wage_base - running total)).
            wage_base defaults to that YEAR's Social
            Security wage base
      box4  Social Security tax withheld
      box5  Medicare wages and tips = sum of gross
            (Medicare has no wage base)
      box6  Medicare tax withheld
            = medicare_tax + additional_medicare
      box16 state wages = sum of gross
      box17 state income tax withheld

    Also returns "state" (the employee's state that
    year - the most recent entry's state), "count"
    (entries in the year) and "notes" (a list of plain
    warnings, e.g. when the year's entries span more
    than one state: the boxes are NOT split by state -
    the most recent state is used and the mix is
    flagged for a human to review). All money rounded
    half up to cents."""
    year = int(year)
    if wage_base is None:
        wage_base = SOCIAL_SECURITY_WAGE_BASES.get(year)
    rows = entries_for(frame, employee)
    if len(rows) > 0:
        years = pd.to_datetime(
            rows["pay_date"], errors="coerce").dt.year
        rows = rows[years == year]
    notes = []
    if len(rows) == 0:
        notes.append(
            "No saved paychecks for %s in %d - every box "
            "is $0.00." % (employee, year))
        return {
            "employee": str(employee), "year": year,
            "state": "", "count": 0,
            "box1": 0.0, "box2": 0.0, "box3": 0.0,
            "box4": 0.0, "box5": 0.0, "box6": 0.0,
            "box16": 0.0, "box17": 0.0,
            "notes": notes,
        }

    rows = rows.assign(
        _date=pd.to_datetime(rows["pay_date"],
                             errors="coerce"))
    rows = rows.sort_values(
        "_date", kind="stable").reset_index(drop=True)

    if wage_base is None:
        wage_base = float("inf")
        notes.append(
            "The Social Security wage base for %d is not in "
            "the calculator, so Box 3 is not capped - check "
            "it against the SSA limit." % year)
    wage_base = float(wage_base)
    box3 = 0.0
    running = 0.0
    for gross in rows["gross"]:
        room = max(0.0, wage_base - running)
        box3 += min(float(gross), room)
        running += float(gross)

    states = [s for s in rows["state"].tolist() if s]
    state = states[-1] if states else ""
    if len(set(states)) > 1:
        notes.append(
            "This employee's %d paychecks span more than "
            "one state (%s). The draft uses the most "
            "recent state (%s) for Boxes 16-17 and does "
            "NOT split wages by state - review before "
            "filing; a real W-2 is filed per state."
            % (year, ", ".join(sorted(set(states))),
               state))

    return {
        "employee": str(employee), "year": year,
        "state": state, "count": int(len(rows)),
        "box1": _money(rows["gross"].sum()),
        "box2": _money(rows["federal"].sum()),
        "box3": _money(box3),
        "box4": _money(rows["ss_tax"].sum()),
        "box5": _money(rows["gross"].sum()),
        "box6": _money(
            rows["medicare_tax"].sum()
            + rows["additional_medicare"].sum()),
        "box16": _money(rows["gross"].sum()),
        "box17": _money(rows["state_tax"].sum()),
        "notes": notes,
    }

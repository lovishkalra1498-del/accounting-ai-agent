"""Payroll calculator - employee-paid state taxes
(v3.6).

Pure functions, no Streamlit imports, so the math can
be tested on its own. This module is the third layer of
the paycheck calculator, alongside the federal engine
(src/payroll.py) and the state income-tax engine
(src/payroll_states.py): the deductions some states
take from the EMPLOYEE's side of the paycheck that are
NOT income tax - employee unemployment contributions,
state disability insurance, and paid family & medical
leave (PFML) employee shares.

Design rules:
  - This layer switches on by STATE ALONE. It applies
    even where the state's income tax is not in the
    calculator yet, and even in "no income tax" states:
    Washington has no wage income tax, but a WA
    paycheck still loses ~1.24% to Paid Leave + WA
    Cares. Before this module, a WA paycheck wrongly
    showed $0 of state deductions.
  - Pennsylvania is NOT in this table: PA's employee
    UC (0.07%) already ships in src/payroll_states.py
    (pa_employee_uc, v3.5), so employee_taxes("PA")
    returns no lines - never double-apply.
  - Hawaii TDI is NOT in this table: it has no fixed
    rate (it is up to half the employer's plan premium,
    capped per week), so there is nothing honest to
    hard-code. employee_taxes("HI") returns no lines.
  - Where a program lets the employer cover part of
    the employee share (the PFML states), the table
    codes the EMPLOYEE MAXIMUM - the most that may
    come out of the paycheck. The app says so in a
    caption next to the calculator.

Rates are tax year 2025, researched and verified
against official state sources in December 2026 (see
state-local-tax-research.md in the v3.5 build folder).
EVERY rate and cap below resets each January - refresh
this table in the same January pass as
payroll_tables.py and payroll_states.py. 2026 figures
already gathered (for that refresh): CA SDI 1.3%;
NJ UI+Workforce 0.425% on a $44,800 base, TDI 0.19%,
FLI 0.23%; WA Paid Leave employee share ~0.807%;
CO FAMLI employee 0.44%; AK UI 0.50% on a $54,200
base.

Wage caps: a line's taxable wages for this paycheck
are min(gross, max(0, cap - wages already paid this
year)) - the same "wages already paid this year"
figure the app already asks for (it also drives the
Social Security wage base). cap None means no cap:
the whole gross is charged every paycheck.

Rounding rule (same as the other payroll modules):
each line is rounded HALF UP to whole cents (Decimal
quantize, ROUND_HALF_UP), and the returned total is
the sum of the rounded lines.
"""
from decimal import Decimal, ROUND_HALF_UP

TAX_YEAR = 2025

# 2025 Social Security wage base - the same value as
# SOCIAL_SECURITY_WAGE_BASE in src/payroll_tables.py
# (and DEFAULT_WAGE_BASE in src/payroll_ledger.py),
# repeated here so this module has no import-time
# dependency on the tables. Several PFML programs cap
# contributions at this base.
SS_WAGE_BASE = 176100.0

# The table: (state, breakdown label, step-by-step
# name, rate, annual wage cap or None).
#
# January-refresh notes per line are in the comments;
# sources are the official state pages gathered in
# state-local-tax-research.md (v3.5 build folder).
EMPLOYEE_TAXES = [
    # Alaska: one of only three states charging
    # employees unemployment contributions (AK Dept.
    # of Labor). 2026: same 0.50%, base $54,200.
    ("AK", "Unemployment (AK)", "AK unemployment",
     0.005, 51700.0),
    # California: SDI is 100% employee-funded and
    # covers disability + paid family leave together
    # (CA EDD). No wage cap since 2024. 2026: 1.3%.
    ("CA", "California SDI", "CA SDI",
     0.012, None),
    # Colorado FAMLI: total 0.9% split 50/50, so the
    # employee share is 0.45% (CO Dept. of Labor).
    # 2026: employee 0.44%.
    ("CO", "Colorado FAMLI", "CO FAMLI",
     0.0045, SS_WAGE_BASE),
    # Connecticut Paid Leave: 100% employee-funded.
    ("CT", "Connecticut Paid Leave", "CT Paid Leave",
     0.005, SS_WAGE_BASE),
    # Delaware Paid Leave: total 0.8%; the employer
    # may deduct UP TO half, so 0.4% is the employee
    # maximum.
    ("DE", "Delaware Paid Leave (up to)",
     "DE Paid Leave", 0.004, SS_WAGE_BASE),
    # Maine PFML: total 1.0% at employers with 15+
    # staff (employee up to half); employers under 15
    # owe 0.5% total, all of which may come from the
    # employee - so 0.5% is the employee maximum
    # either way. Rate fixed 2025-2027.
    ("ME", "Maine PFML (up to)", "ME PFML",
     0.005, SS_WAGE_BASE),
    # Massachusetts PFML: the employee maximum is
    # 0.46% (medical 0.28% + family 0.18%); larger
    # employers must cover part of the medical share
    # themselves (MA DFML).
    ("MA", "Massachusetts PFML (employee maximum)",
     "MA PFML", 0.0046, SS_WAGE_BASE),
    # New Jersey is a bundle with TWO different wage
    # caps, so it stays three separate lines, the way
    # NJ pay stubs show them (NJ Division of Employer
    # Accounts). 2026: UI+Workforce 0.425% on $44,800,
    # TDI 0.19%, FLI 0.23%.
    ("NJ", "Unemployment + Workforce (NJ)",
     "NJ Unemployment + Workforce", 0.00425, 43300.0),
    ("NJ", "Disability (TDI) (NJ)", "NJ Disability (TDI)",
     0.0023, 165400.0),
    ("NJ", "Family Leave (FLI) (NJ)",
     "NJ Family Leave (FLI)", 0.0033, 165400.0),
    # New York Paid Family Leave: 100% employee-funded,
    # 0.388% of wages up to an annual maximum of
    # $354.53 - expressed here as the equivalent wage
    # cap ($354.53 / 0.388% = $91,374 of wages).
    ("NY", "New York Paid Family Leave "
     "(annual max $354.53)", "NY Paid Family Leave",
     0.00388, 91374.0),
    # Oregon: Paid Leave Oregon takes a 0.6% employee
    # share of a 1.0% total; PLUS the statewide transit
    # tax, 0.1% of wages with no cap, withheld from
    # every Oregon paycheck (OR Dept. of Revenue).
    ("OR", "Oregon Paid Leave", "OR Paid Leave",
     0.006, SS_WAGE_BASE),
    ("OR", "Oregon statewide transit tax",
     "OR statewide transit tax", 0.001, None),
    # Rhode Island TDI/TCI: 100% employee-paid
    # (RI Dept. of Labor and Training).
    ("RI", "Rhode Island TDI", "RI TDI",
     0.013, 89200.0),
    # Washington: Paid Leave's employee share is
    # 71.52% of the 0.92% total premium = ~0.658%
    # (WA Employment Security Dept.); WA Cares, the
    # long-term-care program, is a separate 0.58% with
    # NO wage cap. 2026: Paid Leave employee ~0.807%.
    ("WA", "Washington Paid Leave", "WA Paid Leave",
     0.00658, SS_WAGE_BASE),
    ("WA", "WA Cares (long-term care)", "WA Cares",
     0.0058, None),
    # Minnesota Paid Leave - DO NOT ACTIVATE for the
    # 2025 tables: contributions start January 1,
    # 2026. Uncomment in the January 2026 refresh
    # (total 0.88%, employer pays at least half, so
    # the employee maximum is 0.44%, cap = SS base):
    # ("MN", "Minnesota Paid Leave (up to)",
    #  "MN Paid Leave", 0.0044, SS_WAGE_BASE),
]


def _money(value):
    """Round half up to cents; return a float."""
    return float(
        Decimal(str(value)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP))


def _fmt(value):
    return "$" + format(float(value), ",.2f")


def _pct(rate):
    """A rate as a percent string with no trailing
    zeros: 0.00658 -> '0.658', 0.012 -> '1.2'."""
    text = format(rate * 100, ".3f")
    return text.rstrip("0").rstrip(".")


def employee_taxes(state_code, gross_period,
                   ytd_wages_before=0.0):
    """Employee-paid state taxes for one paycheck -
    the disability / paid-leave / unemployment lines
    that are NOT income tax.

    Returns (lines, total, steps):
      lines - a list of (label, amount) tuples, one
        per deduction that is non-zero on this
        paycheck, in table order. Zero lines are
        omitted (a wage cap already reached means the
        deduction simply does not appear).
      total - the sum of the line amounts, rounded
        half up to cents.
      steps - one plain math string per line, in the
        same order, for the step-by-step view.

    Applies by state alone: states with no entry in
    the table (including PA, whose employee UC ships
    in payroll_states.pa_employee_uc, and HI, whose
    TDI has no fixed rate) return ([], 0.0, []).
    """
    code = str(state_code).strip().upper()
    gross = float(gross_period)
    ytd = float(ytd_wages_before or 0.0)
    lines = []
    steps = []
    total = 0.0
    for st, label, step_name, rate, cap in EMPLOYEE_TAXES:
        if st != code:
            continue
        if cap is None:
            taxable = gross
        else:
            taxable = min(gross, max(0.0, cap - ytd))
        amount = _money(taxable * rate)
        if amount <= 0:
            continue
        lines.append((label, amount))
        total += amount
        if cap is not None and taxable < gross:
            steps.append(
                "%s: %s of wages still under the %s "
                "annual cap x %s%% = %s"
                % (step_name, _fmt(taxable), _fmt(cap),
                   _pct(rate), _fmt(amount)))
        else:
            steps.append(
                "%s: %s x %s%% = %s"
                % (step_name, _fmt(taxable), _pct(rate),
                   _fmt(amount)))
    return lines, _money(total), steps

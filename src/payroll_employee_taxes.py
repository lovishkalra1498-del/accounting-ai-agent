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

Rates are kept per tax year (the year of the pay date),
from the state agencies' own pages, checked on December
31, 2026. EVERY rate and cap resets each January - add
the new year here in the same January pass as
payroll_tables.py and payroll_states.py. A year missing
from a line means the program did not collect that year.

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

from src.payroll_tables import SOCIAL_SECURITY_WAGE_BASES, check_year

# Several programs stop at the Social Security wage base.
_SS = SOCIAL_SECURITY_WAGE_BASES

# The table: (state, breakdown label, step-by-step name,
# {tax year: (rate, annual wage cap or None)}). "{max}" in a
# label is the most the line can come to in that year.
EMPLOYEE_TAXES = [
    # Alaska Dept. of Labor, "Unemployment Insurance Tax Rates".
    ("AK", "Unemployment (AK)", "AK unemployment", {
        2025: (0.005, 51700.0),
        2026: (0.005, 54200.0),
        2027: (0.005, 56900.0)}),
    # California EDD: SDI, disability + paid family leave
    # together, all wages (no cap since 2024).
    ("CA", "California SDI", "CA SDI", {
        2025: (0.012, None),
        2026: (0.013, None),
        2027: (0.014, None)}),
    # Colorado FAMLI: total 0.9% / 0.88% / 0.86%, split 50/50.
    ("CO", "Colorado FAMLI", "CO FAMLI", {
        2025: (0.0045, _SS[2025]),
        2026: (0.0044, _SS[2026]),
        2027: (0.0043, _SS[2027])}),
    # Connecticut Paid Leave: all employee-funded. The board
    # kept 0.5% for 2027.
    ("CT", "Connecticut Paid Leave", "CT Paid Leave", {
        2025: (0.005, _SS[2025]),
        2026: (0.005, _SS[2026]),
        2027: (0.005, _SS[2027])}),
    # Delaware Paid Leave: total 0.8%, the employer may deduct
    # up to half. The law sets 2025 and 2026; no other rate is
    # published for 2027, and the regulations (6.6) renew the
    # current one. RECHECK in January 2027.
    ("DE", "Delaware Paid Leave (up to)", "DE Paid Leave", {
        2025: (0.004, _SS[2025]),
        2026: (0.004, _SS[2026]),
        2027: (0.004, _SS[2027])}),
    # Maine PFML: total 1.0% with 15+ staff (employee up to
    # half), 0.5% under 15 (all of it may be deducted) - so 0.5%
    # is the employee maximum either way, 2025 through 2027.
    ("ME", "Maine PFML (up to)", "ME PFML", {
        2025: (0.005, _SS[2025]),
        2026: (0.005, _SS[2026]),
        2027: (0.005, _SS[2027])}),
    # Maryland paid leave (FAMLI): collection starts with wages
    # paid on January 1, 2027. Total 0.9%, employee up to half.
    ("MD", "Maryland Paid Leave (up to)", "MD Paid Leave", {
        2027: (0.0045, _SS[2027])}),
    # Massachusetts PFML: the employee maximum is 0.46% in all
    # three years, at small and large employers. In 2027 it is
    # made up differently (medical 0.18% + family 0.28%).
    ("MA", "Massachusetts PFML (employee maximum)",
     "MA PFML", {
        2025: (0.0046, _SS[2025]),
        2026: (0.0046, _SS[2026]),
        2027: (0.0046, _SS[2027])}),
    # Minnesota Paid Leave: collection started January 1, 2026.
    # Total 0.88%, employee up to half. The state rounds the
    # Social Security base to the nearest $1,000.
    ("MN", "Minnesota Paid Leave (up to)", "MN Paid Leave", {
        2026: (0.0044, 185000.0),
        2027: (0.0044, 192000.0)}),
    # New Jersey has TWO different wage caps, so it stays three
    # lines, the way NJ pay stubs show them (NJ Division of
    # Employer Accounts, "Rate Information"). The first is
    # UI 0.3825% + workforce 0.0425%.
    ("NJ", "Unemployment + Workforce (NJ)",
     "NJ Unemployment + Workforce", {
        2025: (0.00425, 43300.0),
        2026: (0.00425, 44800.0),
        2027: (0.00425, 46400.0)}),
    ("NJ", "Disability (TDI) (NJ)", "NJ Disability (TDI)", {
        2025: (0.0023, 165400.0),
        2026: (0.0019, 171100.0),
        2027: (0.0024, 177100.0)}),
    ("NJ", "Family Leave (FLI) (NJ)",
     "NJ Family Leave (FLI)", {
        2025: (0.0033, 165400.0),
        2026: (0.0023, 171100.0),
        2027: (0.0024, 177100.0)}),
    # New York Paid Family Leave: the state (DFS) publishes a
    # rate and a yearly maximum - $354.53, $411.91 and $451.81 -
    # kept here as the wages that reach that maximum.
    ("NY", "New York Paid Family Leave (annual max {max})",
     "NY Paid Family Leave", {
        2025: (0.00388, 91374.0),
        2026: (0.00432, 95350.0),
        2027: (0.00452, 99958.0)}),
    # Oregon: Paid Leave Oregon, 60% of a 1.0% total; PLUS the
    # statewide transit tax on all wages. Voters rejected the
    # increase to 0.2% (Measure 120, May 2026), so it is 0.1%.
    ("OR", "Oregon Paid Leave", "OR Paid Leave", {
        2025: (0.006, _SS[2025]),
        2026: (0.006, _SS[2026]),
        2027: (0.006, _SS[2027])}),
    ("OR", "Oregon statewide transit tax",
     "OR statewide transit tax", {
        2025: (0.001, None),
        2026: (0.001, None),
        2027: (0.001, None)}),
    # Rhode Island TDI/TCI: all employee-paid (RI DLT).
    ("RI", "Rhode Island TDI", "RI TDI", {
        2025: (0.013, 89200.0),
        2026: (0.011, 100000.0),
        2027: (0.012, 100000.0)}),
    # Washington Paid Leave: the employee pays 71.52% of 0.92%,
    # 71.43% of 1.13% and 70.70% of 1.20%. WA Cares, long-term
    # care, is a separate 0.58% with NO wage cap.
    ("WA", "Washington Paid Leave", "WA Paid Leave", {
        2025: (0.00658, _SS[2025]),
        2026: (0.0113 * 0.7143, _SS[2026]),
        2027: (0.0120 * 0.7070, _SS[2027])}),
    ("WA", "WA Cares (long-term care)", "WA Cares", {
        2025: (0.0058, None),
        2026: (0.0058, None),
        2027: (0.0058, None)}),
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
    text = format(rate * 100, ".4f")
    return text.rstrip("0").rstrip(".")


def employee_taxes(state_code, gross_period,
                   ytd_wages_before=0.0, *, tax_year):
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
    year = check_year(tax_year)
    for st, label, step_name, by_year in EMPLOYEE_TAXES:
        if st != code or year not in by_year:
            continue
        rate, cap = by_year[year]
        if cap is not None:
            label = label.replace("{max}", _fmt(cap * rate))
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

"""Payroll calculator - state engine (v2.8 step 2, batch 1).

Pure functions, no Streamlit imports, so the math can be
tested on its own. This module is the STATE half of the
paycheck calculator; the federal half lives in
src/payroll.py with its tables in src/payroll_tables.py.

Design: states are added in BATCHES. Each implemented
state has a spec in STATE_SPECS below; every other state
reports status "pending" and amount 0.0 with a loud note
- a pending state's tax is NEVER silently presented as
really $0. Values are kept per tax year (the year of the
pay date) and, like payroll_tables.py, this file gets a
new year each January.

Batch 1 (this build):
  - No wage income tax: AK, FL, NV, NH, SD, TN, TX, WA,
    WY (status "no_tax").
  - PA: flat 3.07% of gross compensation.
  - NC: annualized percentage method, the NC-30
    withholding rate over the NC-30 standard deduction.

v3.5 addition - two further paycheck deductions that
sit alongside state withholding, both validated against
a real Scranton, PA pay stub in December 2026:
  - local_tax(): a LOCAL income tax at a rate the user
    types in (e.g. a PA local Earned Income Tax - the
    stub's "Loc_Income" line was exactly 1.00% of
    gross). The agent does not look rates up: Act 32
    rates are set by the employee's home municipality /
    school district and vary too much to guess.
  - pa_employee_uc(): Pennsylvania's EMPLOYEE
    unemployment compensation (UC) contribution,
    automatic for PA - the stub's "St_Unemp" line was
    exactly 0.07% of gross.

Rounding rule (same as src/payroll.py): the per-period
withholding that leaves this module is rounded HALF UP
to whole cents (Decimal quantize, ROUND_HALF_UP); annual
intermediates are carried unrounded.
"""
from decimal import Decimal, ROUND_HALF_UP

from src.payroll_tables import check_year

# All 50 states + DC, code -> name, in name order (this
# is the order the app's dropdown shows).
STATES = {
    "AL": "Alabama",
    "AK": "Alaska",
    "AZ": "Arizona",
    "AR": "Arkansas",
    "CA": "California",
    "CO": "Colorado",
    "CT": "Connecticut",
    "DE": "Delaware",
    "DC": "District of Columbia",
    "FL": "Florida",
    "GA": "Georgia",
    "HI": "Hawaii",
    "ID": "Idaho",
    "IL": "Illinois",
    "IN": "Indiana",
    "IA": "Iowa",
    "KS": "Kansas",
    "KY": "Kentucky",
    "LA": "Louisiana",
    "ME": "Maine",
    "MD": "Maryland",
    "MA": "Massachusetts",
    "MI": "Michigan",
    "MN": "Minnesota",
    "MS": "Mississippi",
    "MO": "Missouri",
    "MT": "Montana",
    "NE": "Nebraska",
    "NV": "Nevada",
    "NH": "New Hampshire",
    "NJ": "New Jersey",
    "NM": "New Mexico",
    "NY": "New York",
    "NC": "North Carolina",
    "ND": "North Dakota",
    "OH": "Ohio",
    "OK": "Oklahoma",
    "OR": "Oregon",
    "PA": "Pennsylvania",
    "RI": "Rhode Island",
    "SC": "South Carolina",
    "SD": "South Dakota",
    "TN": "Tennessee",
    "TX": "Texas",
    "UT": "Utah",
    "VT": "Vermont",
    "VA": "Virginia",
    "WA": "Washington",
    "WV": "West Virginia",
    "WI": "Wisconsin",
    "WY": "Wyoming",
}

# States with no tax on WAGES. Sources (2025): the nine
# states that levy no broad wage income tax. Notes:
# - NH repealed its interest & dividends tax effective
#   2025 and has never taxed wages.
# - TN's Hall tax on interest/dividends was repealed in
#   2021; wages were never taxed.
# - WA has no wage income tax (its capital-gains excise
#   tax is not a wage tax and is out of scope here).
NO_TAX_STATES = ("AK", "FL", "NV", "NH", "SD", "TN",
                 "TX", "WA", "WY")

# Per-state withholding specs for the implemented states.
# kind "flat_rate": withholding = gross x rate, per
#   period (PA: 3.07% flat on compensation - 72 P.S.
#   13-40; PA has no standard deduction or personal
#   allowances for withholding purposes).
# kind "annualized_std": annualized percentage method -
#   tax = max(0, gross x periods - standard deduction
#   for the filing status) x rate / periods. NC: the
#   NC-30 employer tables, which are NOT the tax-return
#   figures: the withholding rate is the income tax
#   rate plus 0.1% (4.25%, 3.99% and 3.49% for 2025, 2026
#   and 2027), and a married
#   employee gets the Single 12,750 deduction, not the
#   25,500 joint one. Head of Household is 19,125.
STATE_SPECS = {
    "PA": {
        "kind": "flat_rate",
        "rate": {2025: 0.0307, 2026: 0.0307, 2027: 0.0307},
    },
    "NC": {
        "kind": "annualized_std",
        "rate": {2025: 0.0435, 2026: 0.0409, 2027: 0.0359},
        "standard_deduction": {
            "single": 12750.0,
            "mfj": 12750.0,
            "hoh": 19125.0,
        },
    },
}

# Pennsylvania EMPLOYEE unemployment compensation (UC)
# contribution rate: PA is one of the few states that
# charges employees a share of the unemployment
# compensation tax - 0.07% of gross wages, with NO wage
# base on the employee share (PA Department of Labor &
# Industry, "Yearly Tax Highlights": 0.07% in 2025, 2026
# and 2027).
# Real-world check (December 2026): a Scranton, PA pay
# stub shows "St_Unemp" of $0.28 on $396.00 of gross -
# exactly 0.07%. Refresh each January with the rest of
# the state tables in this file.
PA_EMPLOYEE_UC_RATE = 0.0007

# Same filing-status mapping as src/payroll.py: the app
# passes the federal status key ("single" / "mfj" /
# "hoh"); full names are accepted too, and Married
# Filing Separately maps to the Single amounts.
_STATUS_ALIASES = {
    "single": "single",
    "s": "single",
    "mfs": "single",
    "married filing separately": "single",
    "mfj": "mfj",
    "married filing jointly": "mfj",
    "hoh": "hoh",
    "head of household": "hoh",
}

_STATUS_LABELS = {
    "single": "Single",
    "mfj": "Married Filing Jointly",
    "hoh": "Head of Household",
}


def _money(value):
    """Round half up to cents; return a float."""
    return float(
        Decimal(str(value)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP))


def _fmt(value):
    return "$" + format(float(value), ",.2f")


def _status_key(filing_status):
    key = _STATUS_ALIASES.get(str(filing_status).strip().lower())
    if key is None:
        raise ValueError("unknown filing status: %r" % (filing_status,))
    return key


def pending_note(state_code):
    """The honest not-included-yet note for a state whose
    INCOME TAX withholding is not implemented. Used in
    the steps and mirrored by the app's warning banner.

    v3.6 wording: the note says INCOME TAX and no longer
    reads as if every state deduction were $0.00 -
    since v3.6 a pending state can still have separate
    employee deductions (disability, paid leave,
    unemployment) from src/payroll_employee_taxes.py,
    and those are listed on their own lines."""
    name = STATES[state_code]
    return (
        "State income tax withholding for %s is not in "
        "the calculator yet - it is added state by state "
        "in batches. The income tax is shown as $0.00 "
        "for now; separate employee deductions for this "
        "state (disability, paid leave, unemployment) "
        "are not part of that $0.00 - when they apply "
        "they are listed on their own lines. Check the "
        "state's own withholding tables before paying."
        % name)


def state_withholding(state_code, gross_period, periods_per_year,
                      filing_status="single", *, tax_year):
    """State income tax withholding for one paycheck.

    Returns (amount, steps, status):
      amount - per-period withholding, rounded half up
        to cents (0.0 for no-tax and pending states);
      steps - a list of plain strings showing the
        state's math line by line (or the honest note);
      status - "ok" (implemented), "no_tax" (the state
        does not tax wages), or "pending" (not in the
        calculator yet - amount 0.0 is a placeholder,
        never a real answer).
    """
    year = check_year(tax_year)
    code = str(state_code).strip().upper()
    if code not in STATES:
        raise ValueError("unknown state code: %r" % (state_code,))
    name = STATES[code]
    gross = float(gross_period)
    periods = int(periods_per_year)

    if code in NO_TAX_STATES:
        steps = [
            "%s (%s) has no state income tax on wages, so "
            "there is nothing to withhold." % (name, code),
            "State withholding this paycheck: $0.00",
        ]
        if code == "NH":
            steps.insert(
                1,
                "New Hampshire taxes interest and dividends "
                "only (and that tax ended in 2025) - wages "
                "were never taxed.")
        return 0.0, steps, "no_tax"

    spec = STATE_SPECS.get(code)
    if spec is None:
        return 0.0, [pending_note(code)], "pending"

    if spec["kind"] == "flat_rate":
        rate = spec["rate"][year]
        amount = _money(gross * rate)
        steps = [
            "%s taxes compensation at a flat %.2f%% - no "
            "standard deduction or allowances for "
            "withholding." % (name, rate * 100),
            "Gross pay %s x %.2f%% = %s"
            % (_fmt(gross), rate * 100, _fmt(amount)),
            "State withholding this paycheck: %s"
            % _fmt(amount),
        ]
        return amount, steps, "ok"

    if spec["kind"] == "annualized_std":
        status = _status_key(filing_status)
        rate = spec["rate"][year]
        deduction = spec["standard_deduction"][status]
        annualized = gross * periods
        taxable = max(0.0, annualized - deduction)
        annual_tax_amount = taxable * rate
        amount = _money(annual_tax_amount / periods)
        steps = [
            "Annualized wages (gross x %d pay periods): %s"
            % (periods, _fmt(annualized)),
            "Less %s standard deduction (%s, %d): %s"
            % (name, _STATUS_LABELS[status], year,
               _fmt(deduction)),
            "Taxable wages: %s" % _fmt(taxable),
            "Annual tax at the flat %.2f%% rate: %s"
            % (rate * 100, _fmt(annual_tax_amount)),
            "Divided by %d pay periods: %s"
            % (periods, _fmt(amount)),
            "State withholding this paycheck: %s"
            % _fmt(amount),
        ]
        return amount, steps, "ok"

    raise ValueError(
        "unknown spec kind for %s: %r" % (code, spec["kind"]))


def local_tax(gross_period, local_rate_pct):
    """Local income tax for one paycheck, at a rate the
    USER types in (a percent, e.g. 1.00 for 1%).

    Local wage taxes - Pennsylvania's local Earned
    Income Tax (EIT) is the common case - are levied by
    the employee's home municipality and school district
    (in PA, under Act 32, the resident rate is compared
    with the work-location non-resident rate), and the
    rates run from about 0.5% to over 3% across hundreds
    of districts. There is no table the calculator could
    honestly ship, so the owner enters the rate from the
    employee's local tax notice; the agent does NOT look
    rates up.

    Returns (amount, steps): amount rounded half up to
    cents. A rate of 0 (or blank / None) means no local
    tax: amount 0.0 and NO steps, so the UI shows no
    local line at all."""
    gross = float(gross_period)
    try:
        rate = float(local_rate_pct or 0.0)
    except (TypeError, ValueError):
        rate = 0.0
    if rate <= 0:
        return 0.0, []
    amount = _money(gross * rate / 100.0)
    steps = [
        "Local tax rate entered by the user: %.2f%% of "
        "gross pay (the calculator does not look local "
        "rates up - they are set by the employee's home "
        "town / school district)." % rate,
        "Gross pay %s x %.2f%% = %s"
        % (_fmt(gross), rate, _fmt(amount)),
        "Local tax this paycheck: %s" % _fmt(amount),
    ]
    return amount, steps


def pa_employee_uc(state_code, gross_period):
    """Pennsylvania employee unemployment compensation
    (UC) contribution for one paycheck.

    Automatic when the selected state is PA; $0.00 with
    no steps for every other state. PA charges the
    EMPLOYEE 0.07% of gross wages toward unemployment
    compensation (in most states only the employer pays
    unemployment tax). There is no wage base on the
    employee share, so the whole gross is charged every
    paycheck, all year.

    Returns (amount, steps)."""
    code = str(state_code).strip().upper()
    if code != "PA":
        return 0.0, []
    gross = float(gross_period)
    amount = _money(gross * PA_EMPLOYEE_UC_RATE)
    steps = [
        "Pennsylvania charges employees an unemployment "
        "compensation (UC) contribution of 0.07% of "
        "gross wages - no wage base, so it applies to "
        "every paycheck.",
        "Gross pay %s x 0.07%% = %s"
        % (_fmt(gross), _fmt(amount)),
        "Pennsylvania UC (employee) this paycheck: %s"
        % _fmt(amount),
    ]
    return amount, steps

"""Payroll calculator - federal engine (v2.7 step 1).

Pure functions, no Streamlit imports, so the math can be
tested on its own. Everything federal only: federal income
tax withholding by the IRS Pub 15-T Percentage Method
(Worksheet 1A, Form W-4 from 2020 or later), plus FICA -
Social Security, Medicare and Additional Medicare. State
withholding is a later step. All table values live in
src/payroll_tables.py, one entry per tax year, so the January
refresh touches one data file only.

Rounding rule (used consistently everywhere below): every
money amount that leaves this module - gross pay, each
withholding component, net pay - is rounded HALF UP to
whole cents (Decimal quantize, ROUND_HALF_UP). Annual
intermediates inside Worksheet 1A are carried unrounded;
only the per-period withholding is rounded, once, at the
end of the worksheet.
"""
from decimal import Decimal, ROUND_HALF_UP

from src.payroll_tables import (
    ADDITIONAL_MEDICARE_RATE,
    ADDITIONAL_MEDICARE_THRESHOLD,
    MEDICARE_RATE,
    SOCIAL_SECURITY_RATE,
    SOCIAL_SECURITY_WAGE_BASES,
    TABLES,
    check_year,
)

_STATUS_ALIASES = {
    "single": "single",
    "s": "single",
    "mfs": "single",  # Pub 15-T: MFS uses the Single tables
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


def annual_tax(taxable, filing_status, tax_year):
    """Federal income tax on an annual taxable amount, using
    the tax_year brackets for the filing status. Returns the
    unrounded tax (0.0 for a taxable amount of 0 or less)."""
    taxable = float(taxable)
    if taxable <= 0:
        return 0.0
    tax = 0.0
    lower = 0.0
    for rate, upper in TABLES[check_year(tax_year)]["brackets"][
            _status_key(filing_status)]:
        if taxable <= lower:
            break
        tax += (min(taxable, upper) - lower) * rate
        lower = upper
    return tax


def step2_annual_tax(taxable, filing_status, tax_year):
    """Tax for a W-4 with the Step 2 box checked. Pub 15-T's
    "Step 2, Checkbox" schedules halve every bracket, not only
    the standard deduction - the same as taxing twice the
    amount on the normal brackets and halving the result."""
    return annual_tax(
        2.0 * float(taxable), filing_status, tax_year) / 2.0


def federal_withholding(gross_period, periods_per_year,
                        filing_status, step2_checked=False,
                        dependents_amount=0.0, other_income=0.0,
                        deductions=0.0, extra_per_period=0.0, *,
                        tax_year):
    """Federal income tax withholding for one paycheck, by
    the Pub 15-T Percentage Method, Worksheet 1A exactly:

      1. annualized wage  = gross_period x periods_per_year
      2. adjusted wage    = annualized + other_income (4a)
                            - deductions (4b)
      3. subtract the standard deduction amount for the
         filing status and the Step 2 checkbox
      4. tentative tax    = annual_tax on the result (with
         the half-width brackets when Step 2 is checked)
      5. subtract the dependents amount (Step 3)
      6. divide by periods_per_year
      7. add extra_per_period (Step 4c); floor at 0

    Returns a dict: "withholding" (cents) plus every
    intermediate, and "steps" - a list of (label, value)
    pairs, values pre-formatted as strings, so the UI can
    show the math line by line.
    """
    year = check_year(tax_year)
    status = _status_key(filing_status)
    periods = int(periods_per_year)
    gross_period = float(gross_period)
    dependents_amount = float(dependents_amount)
    other_income = float(other_income)
    deductions = float(deductions)
    extra_per_period = float(extra_per_period)

    annualized = gross_period * periods
    adjusted = annualized + other_income - deductions
    deduction = TABLES[year]["standard_deduction"][status]
    if step2_checked:  # half, like the brackets below
        deduction /= 2.0
    taxable = max(0.0, adjusted - deduction)
    tentative = (step2_annual_tax(taxable, status, year) if step2_checked
                 else annual_tax(taxable, status, year))
    after_dependents = max(0.0, tentative - dependents_amount)
    per_period = after_dependents / periods
    withholding = _money(max(0.0, per_period + extra_per_period))

    step2_text = "checked" if step2_checked else "not checked"
    steps = [
        ("Annualized wages (gross x %d pay periods)" % periods,
         _fmt(annualized)),
        ("Plus other income (W-4 Step 4a)", _fmt(other_income)),
        ("Less deductions (W-4 Step 4b)", _fmt(deductions)),
        ("Adjusted annual wage", _fmt(adjusted)),
        ("Less standard deduction amount (Pub 15-T, %s, "
         "Step 2 %s)" % (_STATUS_LABELS[status], step2_text),
         _fmt(deduction)),
        ("Taxable wage", _fmt(taxable)),
        ("Tentative annual tax (%d brackets%s)"
         % (year, ", Step 2 half-width" if step2_checked else ""),
         _fmt(tentative)),
        ("Less dependents amount (W-4 Step 3)",
         _fmt(dependents_amount)),
        ("Annual tax after dependents", _fmt(after_dependents)),
        ("Divided by %d pay periods" % periods, _fmt(per_period)),
        ("Plus extra withholding (W-4 Step 4c)",
         _fmt(extra_per_period)),
        ("Federal withholding this paycheck", _fmt(withholding)),
    ]
    return {
        "withholding": withholding,
        "annualized_wage": annualized,
        "adjusted_annual_wage": adjusted,
        "standard_deduction": deduction,
        "taxable_wage": taxable,
        "tentative_annual_tax": tentative,
        "annual_after_dependents": after_dependents,
        "steps": steps,
    }


def _fica_parts(gross_period, ytd_wages_before, tax_year):
    """The taxable slices behind fica(), for the step text."""
    gross = float(gross_period)
    ytd = float(ytd_wages_before)
    wage_base = SOCIAL_SECURITY_WAGE_BASES[check_year(tax_year)]
    ss_taxable = max(0.0, min(gross, wage_base - ytd))
    addl_taxable = min(
        gross, max(0.0, ytd + gross - ADDITIONAL_MEDICARE_THRESHOLD))
    return {
        "wage_base": wage_base,
        "ss_taxable": ss_taxable,
        "ss": _money(ss_taxable * SOCIAL_SECURITY_RATE),
        "medicare": _money(gross * MEDICARE_RATE),
        "addl_taxable": addl_taxable,
        "additional": _money(addl_taxable * ADDITIONAL_MEDICARE_RATE),
    }


def fica(gross_period, ytd_wages_before, tax_year):
    """FICA for one paycheck -> (social_security, medicare,
    additional_medicare), each rounded half up to cents.

    Social Security: 6.2% of the part of the gross that is
    still under the year's wage base, given the wages
    already paid this year (ytd_wages_before). Medicare:
    1.45% of the whole gross. Additional Medicare: 0.9% of
    the part of the gross that pushes the year's wages over
    the $200,000 withholding threshold (the IRS rule is
    based on wages paid in the year, so it is the slice of
    THIS check above the threshold, given the YTD)."""
    parts = _fica_parts(gross_period, ytd_wages_before, tax_year)
    return parts["ss"], parts["medicare"], parts["additional"]


def compute_paycheck(pay_type="hourly", hours=0.0, rate=0.0,
                     annual_salary=0.0, periods_per_year=26,
                     filing_status="single", step2_checked=False,
                     dependents_amount=0.0, other_income=0.0,
                     deductions=0.0, extra_per_period=0.0,
                     ytd_wages_before=0.0, *, tax_year):
    """One full paycheck: gross, federal withholding, FICA,
    net, by the tables of tax_year (the year of the pay date). Returns a dict with every component plus "steps" -
    the full line-by-line math (gross, Worksheet 1A, FICA,
    net) as (label, value) pairs with string values.

    Gross: salary -> annual_salary / periods_per_year.
    Hourly -> hours are the hours worked in the whole pay
    period; overtime is per WEEK: hours over 40 in a week
    are paid at 1.5x. Weeks in a period = 52 / periods, so
    Weekly uses the hours directly and Biweekly treats the
    period as two weeks of hours/2 each (the documented
    assumption for Semi-monthly and Monthly too)."""
    periods = int(periods_per_year)
    status = _status_key(filing_status)
    steps = []

    if str(pay_type).strip().lower() == "salary":
        gross = _money(float(annual_salary) / periods)
        steps.append(("Annual salary", _fmt(annual_salary)))
        steps.append(
            ("Gross pay (salary / %d pay periods)" % periods,
             _fmt(gross)))
    else:
        hours = float(hours)
        rate = float(rate)
        weeks = 52.0 / periods
        per_week = hours / weeks
        regular_pw = min(per_week, 40.0)
        overtime_pw = max(0.0, per_week - 40.0)
        regular_pay = regular_pw * rate * weeks
        overtime_pay = overtime_pw * rate * 1.5 * weeks
        gross = _money(regular_pay + overtime_pay)
        steps.append(("Hours worked this pay period",
                      format(hours, ",.2f")))
        steps.append(("Hourly rate", _fmt(rate)))
        if weeks != 1.0:
            steps.append(
                ("Weeks in this pay period (%g)" % weeks,
                 format(weeks, ",.2f")))
            steps.append(("Hours per week", format(per_week, ",.2f")))
        steps.append(
            ("Regular pay (%g hrs/week x %s x %g week(s))"
             % (regular_pw, _fmt(rate), weeks), _fmt(regular_pay)))
        if overtime_pw > 0:
            steps.append(
                ("Overtime pay (%g hrs/week over 40 x 1.5 x %s "
                 "x %g week(s))"
                 % (overtime_pw, _fmt(rate), weeks),
                 _fmt(overtime_pay)))
        steps.append(("Gross pay", _fmt(gross)))

    fed = federal_withholding(
        gross, periods, status, step2_checked, dependents_amount,
        other_income, deductions, extra_per_period,
        tax_year=tax_year)
    steps.append(("Gross pay for withholding", _fmt(gross)))
    steps.extend(fed["steps"])

    parts = _fica_parts(gross, ytd_wages_before, tax_year)
    ss = parts["ss"]
    medicare = parts["medicare"]
    additional = parts["additional"]
    steps.append(("Year-to-date wages before this check",
                  _fmt(ytd_wages_before)))
    steps.append(
        ("Social Security wages this check (wage base %s)"
         % _fmt(parts["wage_base"]), _fmt(parts["ss_taxable"])))
    steps.append(("Social Security (6.2%)", _fmt(ss)))
    steps.append(("Medicare (1.45% of gross)", _fmt(medicare)))
    steps.append(
        ("Additional Medicare wages over %s"
         % _fmt(ADDITIONAL_MEDICARE_THRESHOLD),
         _fmt(parts["addl_taxable"])))
    steps.append(("Additional Medicare (0.9%)", _fmt(additional)))

    total_withheld = _money(
        fed["withholding"] + ss + medicare + additional)
    net = _money(gross - total_withheld)
    steps.append(("Total withheld", _fmt(total_withheld)))
    steps.append(("Net pay (gross - total withheld)", _fmt(net)))

    return {
        "tax_year": check_year(tax_year),
        "gross": gross,
        "federal": fed["withholding"],
        "social_security": ss,
        "medicare": medicare,
        "additional_medicare": additional,
        "total_withheld": total_withheld,
        "net": net,
        "federal_detail": fed,
        "steps": steps,
    }

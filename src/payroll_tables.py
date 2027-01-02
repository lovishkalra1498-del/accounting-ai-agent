"""Federal payroll tax tables for the payroll calculator.

DATA ONLY, by tax year. The PAY DATE decides the year: wages are
taxed by the tables of the year they are paid in. A year that is
not here is an error, never another year's numbers.

January refresh: add one entry to TABLES (and the same year in
payroll_states.py and payroll_employee_taxes.py).

Sources:
- Income tax: IRS Publication 15-T for each year, "Percentage
  Method Tables for Automated Payroll Systems" (annual, STANDARD
  schedules). The tables are published on the wage before the
  $12,900 / $8,600 of Worksheet 1A line 1g comes off, so here
  standard_deduction = that amount + the top of the 0% band, and
  each bracket top = the published top - the top of the 0% band.
  The "Step 2, Checkbox" schedules are these at half width.
- Social Security wage base: SSA, "Contribution and Benefit Base".
- Additional Medicare Tax: 0.9% withheld on wages over $200,000 in
  a calendar year, whatever the filing status (IRS).

Filing-status keys used everywhere in the payroll code:
  "single" - Single, and also Married Filing Separately
             (Pub 15-T uses the Single tables for MFS)
  "mfj"    - Married Filing Jointly
  "hoh"    - Head of Household
"""

_RATES = (0.10, 0.12, 0.22, 0.24, 0.32, 0.35, 0.37)


def _bands(*tops):
    """[(rate, top of band), ...]; the last band is open."""
    return list(zip(_RATES, tops + (float("inf"),)))


TABLES = {
    2025: {
        "standard_deduction": {
            "mfj": 30000.0, "single": 15000.0, "hoh": 22500.0},
        "brackets": {
            "single": _bands(11925.0, 48475.0, 103350.0, 197300.0,
                             250525.0, 626350.0),
            "mfj": _bands(23850.0, 96950.0, 206700.0, 394600.0,
                          501050.0, 751600.0),
            "hoh": _bands(17000.0, 64850.0, 103350.0, 197300.0,
                          250500.0, 626350.0),
        },
    },
    2026: {
        "standard_deduction": {
            "mfj": 32200.0, "single": 16100.0, "hoh": 24150.0},
        "brackets": {
            "single": _bands(12400.0, 50400.0, 105700.0, 201775.0,
                             256225.0, 640600.0),
            "mfj": _bands(24800.0, 100800.0, 211400.0, 403550.0,
                          512450.0, 768700.0),
            "hoh": _bands(17700.0, 67450.0, 105700.0, 201750.0,
                          256200.0, 640600.0),
        },
    },
    2027: {
        "standard_deduction": {
            "mfj": 33200.0, "single": 16600.0, "hoh": 24925.0},
        "brackets": {
            "single": _bands(12800.0, 52025.0, 109125.0, 208325.0,
                             264550.0, 661375.0),
            "mfj": _bands(25600.0, 104050.0, 218250.0, 416650.0,
                          529100.0, 793650.0),
            "hoh": _bands(18250.0, 69650.0, 109100.0, 208300.0,
                          264550.0, 661350.0),
        },
    },
}

SUPPORTED_YEARS = tuple(sorted(TABLES))

# Social Security wage base by year (SSA). 2024 is kept for W-2
# drafts and reviews of older ledgers only.
SOCIAL_SECURITY_WAGE_BASES = {
    2024: 168600.0,
    2025: 176100.0,
    2026: 184500.0,
    2027: 192300.0,
}

# The same in every year above.
SOCIAL_SECURITY_RATE = 0.062
MEDICARE_RATE = 0.0145
ADDITIONAL_MEDICARE_RATE = 0.009
ADDITIONAL_MEDICARE_THRESHOLD = 200000.0


def check_year(tax_year):
    """The year as an int; ValueError when its tables are not here."""
    year = int(tax_year)
    if year not in TABLES:
        raise ValueError(
            "Payroll tax tables for %d are not in the calculator. It "
            "covers %s." % (year, ", ".join(map(str, SUPPORTED_YEARS))))
    return year

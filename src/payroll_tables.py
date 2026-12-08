"""Federal payroll tax tables for the payroll calculator.

DATA ONLY - no logic lives here, so the January refresh is a
one-file edit: update TAX_YEAR and the numbers below from the
new year's IRS/SSA releases, and nothing else has to change.

Sources (tax year 2025):
- Federal income tax brackets: IRS Rev. Proc. 2024-40
  (2025 inflation adjustments, released 2024-10-22).
- Percentage-method "standard deduction" amounts used in
  Worksheet 1A: IRS Publication 15-T (2025), "Percentage
  Method Tables for Automated Payroll Systems" - the amount
  subtracted at Worksheet 1A step 3 for a Form W-4 from 2020
  or later. When the Step 2 (multiple jobs) box is checked,
  the amount is half.
- Social Security wage base: Social Security Administration,
  2025 contribution and benefit base ($176,100).
- Additional Medicare Tax withholding threshold: IRS rules -
  an employer must withhold the extra 0.9% on wages paid to
  an employee in excess of $200,000 in a calendar year
  (regardless of filing status).

Filing-status keys used everywhere in the payroll code:
  "single" - Single, and also Married Filing Separately
             (Pub 15-T uses the Single tables for MFS)
  "mfj"    - Married Filing Jointly
  "hoh"    - Head of Household
"""

TAX_YEAR = 2025

# 2025 federal income tax brackets (IRS Rev. Proc. 2024-40).
# Each entry is (rate, top of band) - the tax on a taxable
# amount is the sum over bands of rate x the slice of the
# amount that falls inside the band. The last band is open.
BRACKETS = {
    "single": [
        (0.10, 11925.0),
        (0.12, 48475.0),
        (0.22, 103350.0),
        (0.24, 197300.0),
        (0.32, 250525.0),
        (0.35, 626350.0),
        (0.37, float("inf")),
    ],
    "mfj": [
        (0.10, 23850.0),
        (0.12, 96950.0),
        (0.22, 206700.0),
        (0.24, 394600.0),
        (0.32, 501050.0),
        (0.35, 751600.0),
        (0.37, float("inf")),
    ],
    "hoh": [
        (0.10, 17000.0),
        (0.12, 64850.0),
        (0.22, 103350.0),
        (0.24, 197300.0),
        (0.32, 250500.0),
        (0.35, 626350.0),
        (0.37, float("inf")),
    ],
}

# Pub 15-T (2025) Percentage Method, Worksheet 1A step 3:
# the amount subtracted from the adjusted annual wage before
# the tax table is applied (Form W-4 from 2020 or later).
# "checked" = the W-4 Step 2 (multiple jobs) box is checked,
# which halves the amount.
STANDARD_DEDUCTION = {
    "not_checked": {"mfj": 30000.0, "single": 15000.0, "hoh": 22500.0},
    "checked": {"mfj": 15000.0, "single": 7500.0, "hoh": 11250.0},
}

# FICA (2025).
SOCIAL_SECURITY_RATE = 0.062
SOCIAL_SECURITY_WAGE_BASE = 176100.0  # SSA 2025 wage base
MEDICARE_RATE = 0.0145
ADDITIONAL_MEDICARE_RATE = 0.009
# Withholding threshold for Additional Medicare Tax: the
# extra 0.9% is withheld only on wages over this amount in
# the calendar year (IRS rule; not the tax-liability
# threshold, which depends on filing status).
ADDITIONAL_MEDICARE_THRESHOLD = 200000.0

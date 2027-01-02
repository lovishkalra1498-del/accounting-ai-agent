"""Payroll tables for 2025, 2026 and 2027, checked against the
published figures.

Run: python -m pytest tests/test_payroll_years.py
"""
import pandas as pd
import pytest

from src.payroll import compute_paycheck, federal_withholding, fica
from src.payroll_employee_taxes import EMPLOYEE_TAXES, employee_taxes
from src.payroll_ledger import append_entry, empty_ledger, w2_totals
from src.payroll_states import pa_employee_uc, state_withholding
from src.payroll_tables import SUPPORTED_YEARS
from src.reviewer import review_payroll_ledger

# IRS Pub 15-T annual tables, as printed: (bottom of each band,
# tentative amount there). STANDARD first, then Step 2 Checkbox.
PUB_15T = {
    (2025, "mfj", False): [(17100, 0), (40950, 2385), (114050, 11157), (223800, 35302), (411700, 80398), (518150, 114462), (768700, 202154.50)],
    (2025, "single", False): [(6400, 0), (18325, 1192.50), (54875, 5578.50), (109750, 17651), (203700, 40199), (256925, 57231), (632750, 188769.75)],
    (2025, "hoh", False): [(13900, 0), (30900, 1700), (78750, 7442), (117250, 15912), (211200, 38460), (264400, 55484), (640250, 187031.50)],
    (2025, "mfj", True): [(15000, 0), (26925, 1192.50), (63475, 5578.50), (118350, 17651), (212300, 40199), (265525, 57231), (390800, 101077.25)],
    (2025, "single", True): [(7500, 0), (13463, 596.25), (31738, 2789.25), (59175, 8825.50), (106150, 20099.50), (132763, 28615.50), (320675, 94384.88)],
    (2025, "hoh", True): [(11250, 0), (19750, 850), (43675, 3721), (62925, 7956), (109900, 19230), (136500, 27742), (324425, 93515.75)],
    (2026, "mfj", False): [(19300, 0), (44100, 2480), (120100, 11600), (230700, 35932), (422850, 82048), (531750, 116896), (788000, 206583.50)],
    (2026, "single", False): [(7500, 0), (19900, 1240), (57900, 5800), (113200, 17966), (209275, 41024), (263725, 58448), (648100, 192979.25)],
    (2026, "hoh", False): [(15550, 0), (33250, 1770), (83000, 7740), (121250, 16155), (217300, 39207), (271750, 56631), (656150, 191171)],
    (2026, "mfj", True): [(16100, 0), (28500, 1240), (66500, 5800), (121800, 17966), (217875, 41024), (272325, 58448), (400450, 103291.75)],
    (2026, "single", True): [(8050, 0), (14250, 620), (33250, 2900), (60900, 8983), (108938, 20512), (136163, 29224), (328350, 96489.63)],
    (2026, "hoh", True): [(12075, 0), (20925, 885), (45800, 3870), (64925, 8077.50), (112950, 19603.50), (140175, 28315.50), (332375, 95585.50)],
    (2027, "mfj", False): [(20300, 0), (45900, 2560), (124350, 11974), (238550, 37098), (436950, 84714), (549400, 120698), (813950, 213290.50)],
    (2027, "single", False): [(8000, 0), (20800, 1280), (60025, 5987), (117125, 18549), (216325, 42357), (272550, 60349), (669375, 199237.75)],
    (2027, "hoh", False): [(16325, 0), (34575, 1825), (85975, 7993), (125425, 16672), (224625, 40480), (280875, 58480), (677675, 197360)],
    (2027, "mfj", True): [(16600, 0), (29400, 1280), (68625, 5987), (125725, 18549), (224925, 42357), (281150, 60349), (413425, 106645.25)],
    (2027, "single", True): [(8300, 0), (14700, 640), (34313, 2993.50), (62863, 9274.50), (112463, 21178.50), (140575, 30174.50), (338988, 99618.88)],
    (2027, "hoh", True): [(12463, 0), (21588, 912.50), (47288, 3996.50), (67013, 8336), (116613, 20240), (144738, 29240), (343138, 98680)],
}


@pytest.mark.parametrize("key", PUB_15T)
def test_federal_tables_match_pub_15t(key):
    year, status, step2 = key
    # Worksheet 1A line 1g: off the wage before the standard table.
    line_1g = 0 if step2 else (12900 if status == "mfj" else 8600)
    rates = (0.10, 0.12, 0.22, 0.24, 0.32, 0.35, 0.37)
    for (start, tax), rate in zip(PUB_15T[key], rates):
        for above in (0, 1000):
            got = federal_withholding(
                start + line_1g + above, 1, status,
                step2_checked=step2, tax_year=year)["withholding"]
            # The IRS rounds the half-width bands to whole dollars.
            assert got == pytest.approx(
                tax + above * rate, abs=0.20 if step2 else 0.005)


@pytest.mark.parametrize("year,base", [
    (2025, 176100), (2026, 184500), (2027, 192300)])
def test_social_security_stops_at_the_years_wage_base(year, base):
    ss, medicare, additional = fica(5000, base - 1000, year)
    assert (ss, medicare, additional) == (62.0, 72.5, 0.0)
    assert fica(5000, base, year)[0] == 0.0
    assert fica(5000, 199000, year)[2] == 36.0


@pytest.mark.parametrize("year,rate", [
    (2025, 0.0435), (2026, 0.0409), (2027, 0.0359)])
def test_north_carolina(year, rate):
    for status, deduction in (("single", 12750), ("mfj", 12750), ("hoh", 19125)):
        got = state_withholding("NC", 5000, 12, status, tax_year=year)
        assert got[0] == round((60000 - deduction) * rate / 12, 2)


@pytest.mark.parametrize("year", SUPPORTED_YEARS)
def test_pennsylvania(year):
    assert state_withholding("PA", 1000, 26, tax_year=year)[0] == 30.70
    assert pa_employee_uc("PA", 1000)[0] == 0.70


@pytest.mark.parametrize("state,year,amounts", [
    # each line on $1,000 of wages
    ("AK", 2027, [5.00]), ("CA", 2026, [13.00]), ("CA", 2027, [14.00]),
    ("CO", 2026, [4.40]), ("CO", 2027, [4.30]), ("CT", 2027, [5.00]),
    ("DE", 2027, [4.00]), ("ME", 2027, [5.00]), ("MA", 2027, [4.60]),
    ("MD", 2025, []), ("MD", 2026, []), ("MD", 2027, [4.50]),
    ("MN", 2025, []), ("MN", 2026, [4.40]), ("MN", 2027, [4.40]),
    ("NJ", 2026, [4.25, 1.90, 2.30]), ("NJ", 2027, [4.25, 2.40, 2.40]),
    ("NY", 2026, [4.32]), ("NY", 2027, [4.52]),
    ("OR", 2027, [6.00, 1.00]), ("RI", 2026, [11.00]), ("RI", 2027, [12.00]),
    ("WA", 2025, [6.58, 5.80]), ("WA", 2026, [8.07, 5.80]),
    ("WA", 2027, [8.48, 5.80]), ("PA", 2027, []),
])
def test_employee_state_lines(state, year, amounts):
    lines, total, _steps = employee_taxes(state, 1000, tax_year=year)
    assert [amount for _label, amount in lines] == amounts
    assert total == round(sum(amounts), 2)


@pytest.mark.parametrize("state,year,most", [
    ("NY", 2025, 354.53), ("NY", 2026, 411.91), ("NY", 2027, 451.81),
    ("RI", 2026, 1100.00), ("RI", 2027, 1200.00), ("AK", 2027, 284.50),
    ("MN", 2027, 844.80)])
def test_yearly_maximums(state, year, most):
    lines, total, _steps = employee_taxes(state, 500000, tax_year=year)
    assert total == most
    if state == "NY":
        assert "annual max $%.2f" % most in lines[0][0]


def test_every_running_program_covers_the_newest_year():
    for state, _label, name, by_year in EMPLOYEE_TAXES:
        assert max(SUPPORTED_YEARS) in by_year, (state, name)


def test_a_year_without_tables_is_refused():
    for year in (2024, 2028):
        with pytest.raises(ValueError, match="not in the calculator"):
            compute_paycheck("salary", annual_salary=52000, tax_year=year)
        with pytest.raises(ValueError, match="not in the calculator"):
            state_withholding("PA", 1000, 26, tax_year=year)
        with pytest.raises(ValueError, match="not in the calculator"):
            employee_taxes("CA", 1000, tax_year=year)


def _ledger(year, gross):
    frame = empty_ledger()
    before = 0.0
    for month in (6, 12):
        pay = compute_paycheck("salary", annual_salary=gross * 12,
                               periods_per_year=12, ytd_wages_before=before,
                               tax_year=year)
        frame = append_entry(frame, {
            "employee": "Pat Lee", "pay_date": "%d-%02d-15" % (year, month),
            "state": "TX", "gross": pay["gross"], "federal": pay["federal"],
            "ss_tax": pay["social_security"], "medicare_tax": pay["medicare"],
            "additional_medicare": pay["additional_medicare"],
            "net": pay["net"]})
        before += gross
    return frame


@pytest.mark.parametrize("year,base", [
    (2025, 176100), (2026, 184500), (2027, 192300)])
def test_w2_draft_and_reviewer_use_the_same_years_base(year, base):
    frame = _ledger(year, 110000)
    w2 = w2_totals(frame, "Pat Lee", year)
    assert w2["box3"] == base
    assert w2["box4"] == pytest.approx(base * 0.062, abs=0.01)
    assert review_payroll_ledger(frame.to_dict("records")) == []


def test_w2_for_an_unknown_year_says_so():
    frame = pd.DataFrame([{"employee": "Pat Lee", "pay_date": "2031-01-15",
                           "state": "TX", "gross": 1000}])
    w2 = w2_totals(frame, "Pat Lee", 2031)
    assert w2["box3"] == 1000
    assert "wage base for 2031" in w2["notes"][0]

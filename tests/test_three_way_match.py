"""Three-way match tests.  Run: python -m pytest tests"""
import os
import sys

import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.three_way_match import run_match


def inv(number, qty=5, price=180, vendor="NorthPeak IT", po="PO-1",
        item="Dock", date="2026-12-03", total=None, tax=0, gid=None):
    if total is None:
        total = round(qty * price * (1 + tax / 100), 2)
    return dict(invoice_id=gid or number, invoice_number=number,
                vendor=vendor, invoice_date=date, po_number=po, item=item,
                qty_billed=qty, unit_price=price, tax_pct=tax,
                stated_total=total)


PO = pd.DataFrame([dict(po_number="PO-1", vendor="NorthPeak IT",
                        item="Dock", qty_ordered=5, unit_price=180)])
GOT = pd.DataFrame([dict(po_number="PO-1", item="Dock", qty_received=5)])


def verdicts(*invoices, po=PO, got=GOT, history=None):
    rows = [r for i in invoices for r in (i if isinstance(i, list) else [i])]
    return [r["verdict"] for r in run_match(
        pd.DataFrame(rows), po, got,
        None if history is None else pd.DataFrame(history))]


def test_clean_invoice_passes():
    assert verdicts(inv("A1")) == ["PAY"]


def test_same_goods_cannot_be_billed_twice():
    assert verdicts(inv("A1"), inv("A2", date="2026-12-09")) == [
        "PAY", "HOLD"]


def test_genuine_part_bills_pass_until_the_po_is_used_up():
    assert verdicts(inv("A1", 2), inv("A2", 3), inv("A3", 1)) == [
        "PAY", "PAY", "HOLD"]


def test_goods_split_over_two_lines_of_one_invoice_are_added_up():
    assert verdicts([inv("A1", 3, total=1080), inv("A1", 3, total=1080)]
                    ) == ["HOLD"]


def test_earlier_months_count():
    assert verdicts(inv("A2"), history=[inv("A1")]) == ["HOLD"]
    assert verdicts(inv("A1"), history=[inv("A1")]) == ["REJECT"]


def test_an_invoice_on_hold_still_uses_up_quantity():
    assert verdicts(inv("A1", price=200), inv("A2")) == ["HOLD", "HOLD"]


def test_wrong_vendor_is_held_and_does_not_block_the_right_one():
    assert verdicts(inv("Z1", vendor="Some Other Co"), inv("A1")) == [
        "HOLD", "PAY"]


def test_over_shipment_is_not_payable():
    got = GOT.assign(qty_received=9)
    assert verdicts(inv("A1", 9), got=got) == ["HOLD"]


def test_nothing_received_is_not_payable():
    assert verdicts(inv("A1"), got=GOT.iloc[:0]) == ["HOLD"]


@pytest.mark.parametrize("number,vendor", [
    ("INV-2001", "NorthPeak IT"), ("inv 2001", "northpeak it"),
    ("INV2001", "NorthPeak  IT")])
def test_duplicates_are_found_however_they_are_typed(number, vendor):
    first = inv("INV-2001", 1, gid="x")
    assert verdicts(first, inv(number, 1, vendor=vendor, gid="y")) == [
        "PAY", "REJECT"]


def test_same_number_from_two_vendors_is_not_a_duplicate():
    po = pd.concat([PO, PO.assign(po_number="PO-2", vendor="Beacon")])
    got = pd.concat([GOT, GOT.assign(po_number="PO-2")])
    assert verdicts(inv("1001", gid="a"), inv("1001", vendor="Beacon",
                    po="PO-2", gid="b"), po=po, got=got) == ["PAY", "PAY"]


@pytest.mark.parametrize("field", ["qty_billed", "unit_price",
                                   "stated_total"])
@pytest.mark.parametrize("bad", [None, float("nan"), "abc", 0, -5, "inf"])
def test_unreadable_figures_never_pass(field, bad):
    assert verdicts({**inv("A1"), field: bad}) == ["HOLD"]


@pytest.mark.parametrize("field", ["qty_ordered", "unit_price"])
@pytest.mark.parametrize("bad", [None, "abc", 0])
def test_a_broken_po_line_never_passes(field, bad):
    assert verdicts(inv("A1"), po=PO.astype(object).assign(
        **{field: bad})) == ["HOLD"]


@pytest.mark.parametrize("field", ["vendor", "invoice_number",
                                   "po_number", "item"])
def test_blank_identity_never_passes(field):
    assert verdicts({**inv("A1"), field: None}) == ["HOLD"]


def test_price_tolerance_edges():
    assert verdicts(inv("A1", price=183.60)) == ["PAY"]     # exactly +2%
    assert verdicts(inv("A1", price=183.61)) == ["HOLD"]
    low = run_match(pd.DataFrame([inv("A1", price=150)]), PO, GOT)[0]
    assert low["verdict"] == "HOLD" and "below" in low["reasons"][0]


def test_csv_text_and_currency_signs_are_read():
    row = {k: str(v) for k, v in inv("A1").items()}
    row.update(unit_price="$180.00", stated_total="$900.00")
    assert verdicts(row) == ["PAY"]


def test_over_billing_names_the_earlier_invoice():
    r = run_match(pd.DataFrame([inv("A1"), inv("A2")]), PO, GOT)[1]
    assert "A1" in " ".join(r["details"])

# Proof test for the AP/AR + Learn flexible upload (v1.5).
# Run from the project root:  PYTHONPATH=. python tests/flex2_proof.py
# Checks the new bills/payments readers in src/flex_import.py (PDF
# first, then photos - the photo reads make real API calls) and the
# Learn path: a bank-history PDF/photo read by the bank readers
# feeds learn_recurring. Expected numbers come from
# tests/apar_proof.py and tests/learn_proof.py.
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.ap_ar import reconcile_ap_ar
from src.flex_import import extract_bills_pdf, extract_bills_photo
from src.flex_import import extract_payments_pdf, extract_payments_photo
from src.learn_recurring import learn_recurring
from src.pdf_import import extract_bank_pdf
from src.photo_import import extract_bank_photo


def _bytes(path):
    with open(path, "rb") as f:
        return f.read()


bills = extract_bills_pdf(_bytes("tests/sample_bills.pdf"))
assert len(bills) == 8, bills
assert round(float(bills["amount"].sum()), 2) == 11240.00, bills
print("Bills PDF OK: 8 rows, total 11240")

payments = extract_payments_pdf(_bytes("tests/sample_payments.pdf"))
assert len(payments) == 7, payments
assert round(float(payments["amount"].sum()), 2) == 9170.00, payments
print("Payments PDF OK: 7 rows, total 9170")

history = extract_bank_pdf(_bytes("tests/sample_history.pdf"))
assert len(history) == 20, history
found = learn_recurring(history)
assert len(found) == 5, found
print("Learn from history PDF OK: 20 rows scanned, 5 items found")

bills_p = extract_bills_photo("tests/sample_bills.png")
print(bills_p.to_string(index=False))
assert len(bills_p) == 8, bills_p
assert round(float(bills_p["amount"].sum()), 2) == 11240.00, bills_p
print("Bills photo OK: 8 rows, total 11240")

payments_p = extract_payments_photo("tests/sample_payments.png")
print(payments_p.to_string(index=False))
assert len(payments_p) == 7, payments_p
assert round(float(payments_p["amount"].sum()), 2) == 9170.00, payments_p
print("Payments photo OK: 7 rows, total 9170")

detail, open_items, unmatched = reconcile_ap_ar(bills_p, payments_p)
paid = int((detail["status"] == "Paid in full").sum())
partial = int((detail["status"] == "Partially paid").sum())
unpaid = int((detail["status"] == "Unpaid").sum())
open_total = round(float(detail["remaining"].clip(lower=0).sum()), 2)
result = (paid, partial, unpaid, open_total, len(unmatched))
assert result == (5, 1, 2, 2370.00, 1), result
print("AP/AR photo reconcile OK: paid 5, partial 1, unpaid 2, "
      "open 2370, unmatched payments 1")

history_p = extract_bank_photo("tests/sample_history.png")
assert len(history_p) == 20, history_p
found_p = learn_recurring(history_p)
assert len(found_p) == 5, found_p
print("Learn from history photo OK: 20 rows scanned, 5 items found")

print("FLEX2 PROOF OK")

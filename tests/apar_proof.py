# Proof test for src/ap_ar.py — run from the project root:
#   PYTHONPATH=. python tests/apar_proof.py
# 8 sample invoices, 7 sample payments. Expected results:
#   Paid in full: 5 (INV-1001, 1002, 1004, 1005, 1007)
#   Partially paid: 1 (INV-1003 — 2,000 of 2,750; 750 open)
#   Unpaid: 2 (INV-1006 890, INV-1008 730)
#   Open balance total: 2,370.00
#   Unmatched payments: 1 (Mystery Mart, 300.00)
#   Total invoiced 11,240.00 — applied payments 8,870.00 = 2,370.00

import pandas as pd

from src.ap_ar import reconcile_ap_ar

invoices = pd.DataFrame([
    {"date": "2026-11-02", "party": "Acme Supplies", "invoice_no": "INV-1001", "amount": 1200.00},
    {"date": "2026-11-03", "party": "Beacon Office", "invoice_no": "INV-1002", "amount": 450.00},
    {"date": "2026-11-05", "party": "Cedar Hardware", "invoice_no": "INV-1003", "amount": 2750.00},
    {"date": "2026-11-08", "party": "Delta Paper Co", "invoice_no": "INV-1004", "amount": 620.00},
    {"date": "2026-11-10", "party": "Everline Logistics", "invoice_no": "INV-1005", "amount": 3100.00},
    {"date": "2026-11-12", "party": "Fairmont Foods", "invoice_no": "INV-1006", "amount": 890.00},
    {"date": "2026-11-15", "party": "GreenLeaf Services", "invoice_no": "INV-1007", "amount": 1500.00},
    {"date": "2026-11-18", "party": "Harbor Print", "invoice_no": "INV-1008", "amount": 730.00},
])

payments = pd.DataFrame([
    {"date": "2026-11-06", "party": "Acme Supplies", "reference": "INV-1001", "amount": 1200.00},
    {"date": "2026-11-07", "party": "Beacon Office", "reference": "INV-1002", "amount": 450.00},
    {"date": "2026-11-09", "party": "Cedar Hardware", "reference": "INV-1003", "amount": 2000.00},
    {"date": "2026-11-11", "party": "Delta Paper", "reference": "INV-1004", "amount": 620.00},
    {"date": "2026-11-14", "party": "Everline Logistics", "reference": "PAY-2211", "amount": 3100.00},
    {"date": "2026-11-20", "party": "GreenLeaf Services", "reference": "INV-1007", "amount": 1500.00},
    {"date": "2026-11-21", "party": "Mystery Mart", "reference": "PAY-2299", "amount": 300.00},
])

detail, open_items, unmatched_payments = reconcile_ap_ar(invoices, payments)

print(detail.to_string(index=False))
print()
print("Open items:")
print(open_items.to_string(index=False))
print()
print("Unmatched payments:")
print(unmatched_payments.to_string(index=False))
print()
print("Paid in full:", int((detail["status"] == "Paid in full").sum()))
print("Partially paid:", int((detail["status"] == "Partially paid").sum()))
print("Unpaid:", int((detail["status"] == "Unpaid").sum()))
print("Open balance total:", round(float(detail["remaining"].clip(lower=0).sum()), 2))
print("Unmatched payments:", len(unmatched_payments))

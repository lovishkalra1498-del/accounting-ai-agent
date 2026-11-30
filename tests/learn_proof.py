"""Proof test for the recurring-task learner (v1.2 power-up 4).

Reads tests/bank_history.csv - 3 months of sample bank data -
and checks the learner finds exactly the 5 repeating items:
PAYROLL DEPOSIT, RENT PAYMENT, BANK CHARGES and STREAMING
SUBSCRIPTION as High confidence (fixed amount, 3 months), and
ELECTRIC BILL as Medium (amount varies). One-off items and the
twice-in-one-month COFFEE SHOP must NOT be flagged.
"""
import os

import pandas as pd

from src.learn_recurring import learn_recurring

HERE = os.path.dirname(os.path.abspath(__file__))
bank = pd.read_csv(os.path.join(HERE, "bank_history.csv"))
result = learn_recurring(bank)

print(result[[
    "item", "times_seen", "months_seen", "avg_amount",
    "amount_type", "typical_day", "confidence",
]].to_string(index=False))

assert len(result) == 5, "expected 5 recurring items"
by_item = result.set_index("item")
assert by_item.loc["RENT PAYMENT", "avg_amount"] == -1450.00
assert by_item.loc["RENT PAYMENT", "amount_type"] == "Fixed"
assert by_item.loc["RENT PAYMENT", "confidence"] == "High"
assert by_item.loc["PAYROLL DEPOSIT", "avg_amount"] == 3200.00
assert by_item.loc["BANK CHARGES", "months_seen"] == 3
assert by_item.loc["ELECTRIC BILL", "avg_amount"] == -134.12
assert by_item.loc["ELECTRIC BILL", "amount_type"] == "Varies"
assert by_item.loc["ELECTRIC BILL", "confidence"] == "Medium"
assert "AMAZON PURCHASE" not in by_item.index
assert "COFFEE SHOP" not in by_item.index

print()
print("Items found:", len(result))
print("High confidence:", int((result["confidence"] == "High").sum()))
print("PROOF OK")

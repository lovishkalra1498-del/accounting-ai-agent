"""Proof test for the recurring approve flow (v1.3 step 1).

Builds approved rows the way the screen does, appends them to
a starter recurring list, and checks: new items are added,
an item already listed is skipped (never duplicated), the
file keeps its own columns, and a "type" column (guide
format) is filled with "Learned".

Run:  PYTHONPATH=. python tests/learn_approve_proof.py
"""

import os
import sys
import tempfile

import pandas as pd

sys.path.insert(
    0, os.path.join(os.path.dirname(__file__), "..")
)
from src.learn_recurring import (  # noqa: E402
    append_to_recurring,
    build_recurring_rows,
)

tmp = tempfile.mkdtemp()

# Case 1: demo-format file (no type column), one item listed
path1 = os.path.join(tmp, "recurring.csv")
pd.DataFrame([{
    "item": "Rent Payment", "monthly_amount": 1450.0,
    "account_debit": "Rent Expense", "account_credit": "Cash",
}]).to_csv(path1, index=False)

selections = [
    {"item": "RENT PAYMENT", "monthly_amount": 1450.0,
     "account_debit": "Rent Expense", "account_credit": "Cash"},
    {"item": "BANK CHARGES", "monthly_amount": 28.75,
     "account_debit": "Bank Charges Expense",
     "account_credit": "Cash"},
    {"item": "ELECTRIC BILL", "monthly_amount": 134.12,
     "account_debit": "Utilities Expense",
     "account_credit": "Cash"},
]
added, skipped = append_to_recurring(
    build_recurring_rows(selections), path1
)
assert len(added) == 2, added
assert skipped == ["RENT PAYMENT"], skipped
final1 = pd.read_csv(path1)
assert len(final1) == 3, final1
assert list(final1.columns) == [
    "item", "monthly_amount", "account_debit", "account_credit",
]
bc = final1[final1["item"] == "BANK CHARGES"].iloc[0]
assert float(bc["monthly_amount"]) == 28.75
assert bc["account_debit"] == "Bank Charges Expense"
assert bc["account_credit"] == "Cash"

# Case 2: guide-format file (with a type column)
path2 = os.path.join(tmp, "recurring2.csv")
pd.DataFrame([{
    "item": "Depreciation", "type": "Expense",
    "monthly_amount": 210.0,
    "account_debit": "Depreciation Expense",
    "account_credit": "Accumulated Depreciation",
}]).to_csv(path2, index=False)
added2, skipped2 = append_to_recurring(
    build_recurring_rows([{
        "item": "STREAMING SUBSCRIPTION", "monthly_amount": 15.99,
        "account_debit": "Subscriptions Expense",
        "account_credit": "Cash",
    }]),
    path2,
)
assert len(added2) == 1 and skipped2 == []
final2 = pd.read_csv(path2)
assert len(final2) == 2
assert list(final2.columns) == [
    "item", "type", "monthly_amount", "account_debit",
    "account_credit",
]
assert final2.iloc[1]["type"] == "Learned"
assert final2.iloc[1]["item"] == "STREAMING SUBSCRIPTION"

print("Case 1 - added:", len(added),
      "| skipped (already listed):", skipped)
print("Case 2 - added:", len(added2),
      "| type filled as:", final2.iloc[1]["type"])
print("PROOF OK")

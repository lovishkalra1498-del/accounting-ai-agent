# Proof test for src/photo_import.py (v1.3 step 2).
# Run from the project root:  PYTHONPATH=. python tests/photo_proof.py
# Reads tests/sample_statement.png - a picture of the same fictional
# November 2026 statement the PDF proof uses - with Claude vision and
# checks the extracted transactions. Makes ONE real API call.
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.photo_import import extract_bank_photo

df = extract_bank_photo("tests/sample_statement.png")
print(df.to_string(index=False))

assert len(df) == 8, f"expected 8 transactions, got {len(df)}"
total = round(float(df["amount"].sum()), 2)
assert total == 3623.92, f"expected total 3623.92, got {total}"

bank_charges = df[(df["date"] == "2026-11-15")
                  & (df["description"].str.contains("BANK CHARGES"))]
assert len(bank_charges) == 1 and float(bank_charges["amount"].iloc[0]) == -28.75, \
    "BANK CHARGES on 2026-11-15 should be -28.75"

payroll = df[df["description"].str.contains("PAYROLL")]
assert len(payroll) == 1 and float(payroll["amount"].iloc[0]) == 3200.00, \
    "PAYROLL DEPOSIT should be 3200.00"

assert not df["description"].str.contains("OPENING BALANCE").any(), \
    "the opening balance line must be skipped"

print("Rows:", len(df), "| Total:", total)
print("PROOF OK")

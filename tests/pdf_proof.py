# Proof test for src/pdf_import.py — run from the project root:
#   PYTHONPATH=. python tests/pdf_proof.py
# Reads tests/sample_statement.pdf (a fictional statement with an
# opening-balance row that must be skipped). Expected:
#   Rows: 8
#   Total: 3623.92  (money in 5,536.42 - money out 1,912.50)
#   BANK CHARGES on 2026-11-15 = -28.75
#   PAYROLL DEPOSIT on 2026-11-03 = 3200.00

from src.pdf_import import extract_bank_pdf

frame = extract_bank_pdf("tests/sample_statement.pdf")

print(frame.to_string(index=False))
print()
print("Rows:", len(frame))
print("Total:", round(float(frame["amount"].sum()), 2))

charges = frame[frame["description"] == "BANK CHARGES"]
assert len(charges) == 1, "BANK CHARGES row missing"
assert charges.iloc[0]["date"] == "2026-11-15", charges.iloc[0]["date"]
assert float(charges.iloc[0]["amount"]) == -28.75, charges.iloc[0]["amount"]

payroll = frame[frame["description"] == "PAYROLL DEPOSIT"]
assert len(payroll) == 1, "PAYROLL DEPOSIT row missing"
assert float(payroll.iloc[0]["amount"]) == 3200.00, payroll.iloc[0]["amount"]

assert len(frame) == 8, len(frame)
assert round(float(frame["amount"].sum()), 2) == 3623.92
print("PROOF OK")

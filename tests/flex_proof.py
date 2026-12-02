# Proof for src/flex_import.py (flexible upload, v1.4): reads the
# sample GL and recurring files as PDFs (no API key needed) and as
# photos (Claude vision, needs the API key in .env), and checks the
# numbers. Run from the project root:
#   PYTHONPATH=. python tests/flex_proof.py
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.flex_import import (extract_gl_pdf, extract_gl_photo,
                             extract_recurring_pdf, extract_recurring_photo)

T = os.path.join(os.path.dirname(os.path.abspath(__file__)))


def check_gl(frame, label):
    assert list(frame.columns) == ["date", "description", "debit",
                                   "credit", "account"], frame.columns
    assert len(frame) == 5, (label, len(frame))
    assert abs(frame["debit"].sum() - 17900.0) < 0.01, (label, frame["debit"].sum())
    assert abs(frame["credit"].sum() - 4074.25) < 0.01, (label, frame["credit"].sum())
    assert (frame["account"] == "Cash").all(), (label, frame["account"].tolist())
    print(label, "OK: 5 rows, debit total 17900, credit total 4074.25")
    print(frame.to_string(index=False))


def check_rec(frame, label):
    assert list(frame.columns) == ["item", "type", "monthly_amount",
                                   "account_debit", "account_credit"], frame.columns
    assert len(frame) == 3, (label, len(frame))
    assert abs(frame["monthly_amount"].sum() - 3749.0) < 0.01, \
        (label, frame["monthly_amount"].sum())
    assert frame.iloc[0]["account_credit"] == "Rent Payable"
    assert frame.iloc[2]["account_debit"] == "Software Expense"
    print(label, "OK: 3 rows, monthly total 3749")
    print(frame.to_string(index=False))


check_gl(extract_gl_pdf(os.path.join(T, "sample_gl.pdf")), "GL PDF")
check_rec(extract_recurring_pdf(os.path.join(T, "sample_recurring.pdf")),
          "Recurring PDF")
check_gl(extract_gl_photo(os.path.join(T, "sample_gl.png")), "GL photo")
check_rec(extract_recurring_photo(os.path.join(T, "sample_recurring.png")),
          "Recurring photo")
print("FLEX PROOF OK")

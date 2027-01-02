"""v78 60-second demo: one-click practice bank rec.

Built-in dummy data only - no signup, no upload, no
real company numbers. Runs through the exact same
engine as a real close (smart_match + tie_out), so the
$0.00 unexplained tie-out a visitor sees is the real
proof, not a staged screenshot. Eight lines match
exactly; four classic reconciling items stay unmatched
on purpose (bank fee and interest not yet in the GL,
an outstanding check and a deposit in transit not yet
at the bank). The balances below are made up too: both
open at $10,000.00, and the adjusted balances agree.
"""
import pandas as pd

from src.bank_rec import reconcile_bank

_BANK_ROWS = [
    ("2026-10-02", "CUSTOMER RECEIPT - ABC RETAIL", 12500.00),
    ("2026-10-03", "ACH PAYMENT - OFFICE RENT", -3200.00),
    ("2026-10-05", "CHECK 1041 - SUPPLIES CO", -845.50),
    ("2026-10-09", "CUSTOMER RECEIPT - XYZ LABS", 7800.00),
    ("2026-10-12", "PAYROLL - NET PAY", -9650.00),
    ("2026-10-15", "BANK FEE", -35.00),
    ("2026-10-18", "ACH PAYMENT - CLOUD SOFTWARE", -299.00),
    ("2026-10-21", "CUSTOMER RECEIPT - ABC RETAIL", 5400.00),
    ("2026-10-27", "INTEREST EARNED", 42.18),
    ("2026-10-29", "DEPOSIT - UNKNOWN SOURCE", 1500.00),
]

DEMO_BALANCES = {
    "statement_opening": 10000.00,
    "statement_ending": 23212.68,
    "gl_opening": 10000.00,
    "gl_ending": 24605.50,
    "statement_date": "2026-10-31",
}

_GL_ROWS = [
    ("2026-10-02", "CUSTOMER RECEIPT - ABC RETAIL", 12500.00),
    ("2026-10-03", "ACH PAYMENT - OFFICE RENT", -3200.00),
    ("2026-10-05", "CHECK 1041 - SUPPLIES CO", -845.50),
    ("2026-10-09", "CUSTOMER RECEIPT - XYZ LABS", 7800.00),
    ("2026-10-12", "PAYROLL - NET PAY", -9650.00),
    ("2026-10-18", "ACH PAYMENT - CLOUD SOFTWARE", -299.00),
    ("2026-10-21", "CUSTOMER RECEIPT - ABC RETAIL", 5400.00),
    ("2026-10-29", "DEPOSIT - UNKNOWN SOURCE", 1500.00),
    ("2026-10-30", "CHECK 1042 - OUTSTANDING CHECK", -600.00),
    ("2026-10-31", "DEPOSIT - IN TRANSIT", 2000.00),
]


def _frame(rows, source):
    df = pd.DataFrame(rows, columns=["date", "description",
                                     "amount"])
    df["date"] = pd.to_datetime(df["date"])
    df["amount"] = df["amount"].round(2)
    df["source"] = source
    return df


def run_demo_rec():
    """Run the practice rec through the real engine."""
    bank = _frame(_BANK_ROWS, "BANK")
    gl = _frame(_GL_ROWS, "GL")
    rec = reconcile_bank(bank, gl, **DEMO_BALANCES)
    return {
        "bank": bank, "gl": gl, "matched": rec["matched"],
        "unmatched_bank": rec["unmatched_bank"],
        "unmatched_gl": rec["unmatched_gl"],
        "proof": rec["proof"],
        "rec_checks": rec["checks"],
        "unexplained": rec["unexplained"],
    }

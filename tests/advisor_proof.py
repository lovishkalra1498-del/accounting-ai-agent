# Proof test for src/advisor.py — run from the project root:
#   PYTHONPATH=. python tests/advisor_proof.py
# Uses the 4 October sample unmatched items (same ones the whole
# build was verified on). Expected: 4 suggestion rows —
#   Bank Fee        -> suggest a draft journal to record the charge
#   Interest Earned -> suggest a draft journal to record the income
#   Check 1042      -> NO journal; leave unmatched, monitor clearing
#   Deposit in Transit -> NO journal; leave unmatched, verify it clears
# Nothing here touches the real data files.

import pandas as pd

from src.advisor import advise

unmatched = pd.DataFrame([
    {"date": "2026-10-15", "description": "Bank Fee",
     "amount": -35.00, "source": "Bank"},
    {"date": "2026-10-27", "description": "Interest Earned",
     "amount": 42.18, "source": "Bank"},
    {"date": "2026-10-30", "description": "Check 1042",
     "amount": -600.00, "source": "GL"},
    {"date": "2026-10-31", "description": "Deposit in Transit",
     "amount": 2000.00, "source": "GL"},
])

why = pd.DataFrame([
    {"description": "Bank Fee", "amount": -35.00,
     "what_this_means": "A bank charge in the bank statement but not in the books.",
     "what_to_do": "Record the charge in the books."},
    {"description": "Interest Earned", "amount": 42.18,
     "what_this_means": "Interest the bank paid that is not in the books yet.",
     "what_to_do": "Record the interest income in the books."},
    {"description": "Check 1042", "amount": -600.00,
     "what_this_means": "A check written in the books that has not cleared the bank.",
     "what_to_do": "Leave it outstanding and check it clears next period."},
    {"description": "Deposit in Transit", "amount": 2000.00,
     "what_this_means": "A deposit recorded in the books that the bank has not posted yet.",
     "what_to_do": "Leave it and verify it appears on the next bank statement."},
])

result = advise(unmatched, why)
print(result.to_string(index=False))
print("Rows:", len(result))

# Accounting AI Agent

A bank reconciliation and month-end close agent built with Python (pandas, Streamlit, rapidfuzz).

**What it does**
- Accepts raw bank and GL exports as they come — QuickBooks, Tally, and Busy — auto-detecting headings and date styles, so no columns need fixing by hand
- Matches bank lines to GL lines, with each match labelled Exact or Likely, a confidence score, and a plain-English reason
- Explains every unmatched item in plain English (bank fee, interest, outstanding check, deposit in transit) and flags near misses — transposed digits, same amount recorded on a different date, look-alike lines with different amounts
- Drafts the recurring month-end journals (accruals, prepaids, depreciation) from a simple CSV list
- Proves the reconciliation ties out: the bank-vs-GL difference is explained exactly by the unmatched items, with an unexplained difference of $0.00
- Saves everything in one Excel close pack with 9 tabs: Summary, Matched, Unmatched, Draft Journals, Tie-Out, Aging, Why Unmatched, Near Misses, Review and Sign-Off
- Has a simple screen with upload boxes and one Run button — no coding needed to use it
- Includes an AI assistant built into the screen (Claude API) — ask it about any error or unmatched item and it explains it in plain English with steps to fix it

**Screenshots**

Results — matched and unmatched lines with the tie-out proof:

![Results](screenshots/results-top.png)

Every unmatched item explained in plain English:

![Why unmatched](screenshots/why-unmatched.png)

The Tie-Out tab of the Excel close pack:

![Tie-Out](screenshots/tie-out.png)

**Files it needs**
- A bank file and a GL cash file (CSV exports from QuickBooks, Tally, Busy, or your bank), plus a recurring-items file:
  - `bank.csv` — columns: date, description, amount (money in positive, money out negative)
  - `gl_cash.csv` — columns: date, description, debit, credit, account
  - `recurring.csv` — columns: item, type, monthly_amount, account_debit, account_credit
- Raw exports with different heading names also work — the smart import maps them automatically.

**How to run it**
1. Install Python 3.11+ and the libraries: `pip install pandas openpyxl streamlit python-dotenv rapidfuzz`
2. Easiest start — double-click `start.command` (Mac) or `start.bat` (Windows), then open `http://localhost:8501`
3. Upload your bank, GL, and recurring files on the screen, click **Run reconciliation**, and download the Excel close pack from the same page

**Important:** the agent only makes drafts. The accountant checks everything and approves it. It does not post anything on its own.

Demo uses sample data only. Built by Lovish Kalra.

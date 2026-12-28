# Accounting AI Agent

A bank reconciliation and month-end close agent built with Python (pandas, Streamlit, rapidfuzz) — it also reconciles accounts payable and receivable, reads PDF bank statements, and learns a business's recurring tasks on its own.

**What it does**
- Accepts raw bank and GL exports as they come — QuickBooks, Tally, and Busy — auto-detecting headings and date styles, so no columns need fixing by hand
- Matches bank lines to GL lines, with each match labelled Exact or Likely, a confidence score, and a plain-English reason
- Explains every unmatched item in plain English (bank fee, interest, outstanding check, deposit in transit) and flags near misses — transposed digits, same amount recorded on a different date, look-alike lines with different amounts
- Drafts the recurring month-end journals (accruals, prepaids, depreciation) from a simple CSV list
- Reconciles to real balances: you enter the statement and GL ending balances, Mira adjusts each for outstanding items, and any gap shows as an unexplained difference. If a balance is missing it says NOT VERIFIED, never $0.00
- Saves everything in one Excel close pack with 12 tabs: Summary, Matched, Unmatched, Draft Journals, Tie-Out, Rec Status, Open Items, Aging, Why Unmatched, Near Misses, Review and Sign-Off, and Advisor Suggestions
- Has a simple screen with upload boxes and one Run button — no coding needed to use it
- Includes an AI assistant built into the screen (Claude API) — ask it about any error or unmatched item and it explains it in plain English with steps to fix it

**New in v1.2**
- **AI exception advisor** — reviews every unmatched item and suggests the fix with a confidence level: a draft journal where one is needed (bank charges, interest), or leave it unmatched and monitor it (outstanding checks, deposits in transit). Shown on screen and saved as the Advisor Suggestions tab in the close pack
- **AP/AR reconciliation** — upload invoices and payments and it matches them by invoice number first, then by party + amount; shows Paid in full, Partially paid and Unpaid items with open balances and aging, plus payments with no matching invoice. Works for payables and receivables (one tool, a toggle changes the labels) and downloads as its own Excel file
- **PDF bank statement import** — upload a bank statement PDF and it extracts the transactions (date, description, amount) for you; download them as a CSV and reconcile as usual
- **Recurring-task learning** — upload several months of bank history and it learns which items repeat month after month (rent, bank charges, subscriptions, payroll) and suggests them as recurring tasks, with a confidence level for each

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
- Optional, for the extra tools: an invoices CSV and a payments CSV (AP/AR), a bank statement PDF (PDF import), or a bank history CSV covering several months (recurring-task learning).

**How to run it**
1. Install Python 3.11+ and the libraries: `pip install pandas openpyxl streamlit python-dotenv rapidfuzz pdfplumber anthropic`
2. Easiest start — double-click `start.command` (Mac) or `start.bat` (Windows), then open `http://localhost:8501`
3. Upload your bank, GL, and recurring files on the screen, click **Run reconciliation**, and download the Excel close pack from the same page — the AP/AR, PDF import, and recurring-task learning tools are on the same page, below the main run

**Important:** the agent only makes drafts and suggestions. The accountant checks everything and approves it. It does not post anything on its own.

Demo uses sample data only. Built by Lovish Kalra.

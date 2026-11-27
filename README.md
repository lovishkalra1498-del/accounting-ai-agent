# Accounting AI Agent
Bank reconciliation & month-end close agent built with Python, pandas, and Streamlit.
It reads a bank file (bank.csv) and a GL cash file (gl_cash.csv), matches the lines, and flags the ones that do not match.
It drafts recurring month-end journals (rent accrual, prepaid insurance, depreciation) from recurring.csv. All journals are drafts for the accountant to review and approve - nothing posts automatically.
Run it: python -m src.report makes the Excel close pack. PYTHONPATH=. streamlit run src/app.py opens the one-button screen.
Demo uses sample data only. Built by Lovish Kalra.

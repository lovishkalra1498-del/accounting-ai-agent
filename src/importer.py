import csv
import datetime
import io
import re

import openpyxl
import pandas as pd

ALIASES = {
    "date": ["date", "transaction date", "txn date", "voucher date", "trans date"],
    "description": ["description", "memo/description", "memo", "narration", "particulars", "name", "details"],
    "amount": ["amount"],
    "debit": ["debit", "debit amount", "dr", "withdrawal", "money out", "payment"],
    "credit": ["credit", "credit amount", "cr", "deposit", "money in", "receipt"],
    "account": ["account", "account name", "ledger"],
}

def clean_number(x, signed=False):
    """One cell as a float, or None. (500.00) and 500.00- are
    negative. signed=True is for a bank statement's single Amount
    column, where a Dr suffix means money out."""
    if x is None:
        return None
    s = str(x).strip().replace("\u2212", "-")
    if s == "" or s.lower() == "nan":
        return None
    negative = False
    mark = re.search(r"\s*(dr|cr)\.?$", s, re.I)
    if mark:
        s = s[:mark.start()]
        negative = signed and mark.group(1).lower() == "dr"
    if s.startswith("(") and s.endswith(")"):
        negative = True
        s = s[1:-1]
    s = s.replace(",", "").replace("₹", "").replace("$", "").strip()
    if s.endswith("-"):
        negative = True
        s = s[:-1].strip()
    try:
        value = float(s)
    except ValueError:
        return None
    return -abs(value) if negative else value

# The headings of a QuickBooks bank register or a cash book. In the
# books money in is a debit to the bank account and money out is a
# credit, the other way round from a bank statement.
MONEY_IN = ["deposit", "money in", "receipt"]
MONEY_OUT = ["payment", "withdrawal", "money out"]

def find_header_row(raw):
    for i in range(min(15, len(raw))):
        row = [str(v).strip().lower() for v in raw.iloc[i].tolist()]
        has_date = any(v in ALIASES["date"] for v in row)
        has_money = any(v in ALIASES["amount"] + ALIASES["debit"] for v in row)
        if has_date and has_money:
            return i
    raise ValueError("I could not find the heading row. Headings I saw: "
                     + ", ".join(str(v) for v in raw.iloc[0].tolist()))

def _table(rows):
    """Rows of text as one table; short rows are padded."""
    rows = [r for r in rows if any(c.strip() for c in r)]
    if not rows:
        raise ValueError("That file is empty.")
    width = max(len(r) for r in rows)
    return pd.DataFrame([r + [""] * (width - len(r)) for r in rows], dtype=str)

def _cell_text(value):
    if value is None:
        return ""
    if isinstance(value, (datetime.datetime, datetime.date)):
        return value.strftime("%Y-%m-%d")
    return str(value)

def _excel_rows(data):
    """The first sheet that has a heading row. QuickBooks Desktop
    puts a sheet of export tips in front of the report."""
    try:
        book = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    except Exception:
        raise ValueError("I could not open that Excel file. Open it in Excel, "
                         "save it as .xlsx or .csv, and try again.")
    problem = ValueError("That file is empty.")
    for sheet in book.worksheets:
        try:
            raw = _table([[_cell_text(c) for c in row]
                          for row in sheet.iter_rows(values_only=True)])
            find_header_row(raw)
            return raw
        except ValueError as e:
            problem = e
    raise problem

def _read_rows(source):
    """Every row of the CSV or Excel file as text. Exports often
    start with short title lines; pandas sizes the table from the
    first line and drops the wider rows below it, so rows are
    padded here."""
    if hasattr(source, "read"):
        data = source.read()
    else:
        with open(source, "rb") as f:
            data = f.read()
    if data[:4] == b"PK\x03\x04":
        return _excel_rows(data)
    if data[:4] == b"\xd0\xcf\x11\xe0":
        raise ValueError("That is an old Excel file (.xls). Open it in Excel, "
                         "save it as .xlsx or .csv, and try again.")
    if isinstance(data, bytes):
        try:
            data = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            data = data.decode("cp1252", errors="replace")
    return _table(list(csv.reader(io.StringIO(data, newline=""))))

def read_any(source):
    raw = _read_rows(source)
    h = find_header_row(raw)
    cols = [str(v).strip().lower() for v in raw.iloc[h].tolist()]
    df = raw.iloc[h + 1:].copy()
    df.columns = cols
    return df

def pick(df, key):
    for name in ALIASES[key]:
        if name in df.columns:
            return name
    return None

def is_day_first(series):
    """True when the column can only be DD/MM: some first number is
    over 12 and no second number is. One order is chosen for the
    whole file, so 25/10 and 03/10 are both October."""
    parts = series.astype(str).str.extract(
        r"^\s*(\d{1,2})[/.\-](\d{1,2})[/.\-]\d{2,4}")
    first = pd.to_numeric(parts[0], errors="coerce")
    second = pd.to_numeric(parts[1], errors="coerce")
    return bool((first > 12).any() and not (second > 12).any())

def parse_dates(series):
    return pd.to_datetime(series, errors="coerce", format="mixed",
                          dayfirst=is_day_first(series))

def import_bank(source):
    df = read_any(source)
    date_col = pick(df, "date")
    desc_col = pick(df, "description")
    amount_col = pick(df, "amount")
    debit_col = pick(df, "debit")
    credit_col = pick(df, "credit")
    if date_col is None or desc_col is None:
        raise ValueError("Bank file needs a date column and a description column. I found: "
                         + ", ".join(df.columns))
    out = pd.DataFrame()
    out["date"] = parse_dates(df[date_col])
    out["description"] = df[desc_col].astype(str).str.strip()
    if amount_col is not None:
        out["amount"] = df[amount_col].apply(clean_number, signed=True)
    elif debit_col is not None and credit_col is not None:
        debit = df[debit_col].apply(clean_number).astype(float).fillna(0)
        credit = df[credit_col].apply(clean_number).astype(float).fillna(0)
        # Some banks print the money-out column with minus signs.
        if (debit < 0).any() and not (debit > 0).any():
            debit = -debit
        out["amount"] = credit - debit
    else:
        raise ValueError("Bank file needs an Amount column, or Debit and Credit columns. I found: "
                         + ", ".join(df.columns))
    out = out.dropna(subset=["date", "amount"])
    out = out[~out["description"].str.lower().isin(["nan", ""])]
    if out.empty:
        raise ValueError("I could not read any transactions in the bank file. "
                         "Check that each row has a date, a description and an amount.")
    return out.sort_values("date").reset_index(drop=True)

def _first(df, names):
    return next((n for n in names if n in df.columns), None)

def _descriptions(df):
    """QuickBooks leaves the memo blank on many lines, so a blank
    one is filled from the name, then from the transaction type."""
    names = [n for n in ALIASES["description"] + ["payee", "transaction type", "type"]
             if n in df.columns]
    text = pd.Series("", index=df.index)
    for name in names:
        text = text.where(text != "", df[name].astype(str).str.strip())
    return text

def _check_one_account(df, dates):
    """A QuickBooks General Ledger report lists one account after
    another, each under a line with only its name. Only the bank
    account can be matched to the bank, so a report with entries in
    several accounts is refused instead of read as one."""
    accounts, current = [], None
    for cells, date in zip(df.itertuples(index=False), dates):
        filled = [str(c).strip() for c in cells if str(c).strip()]
        if len(filled) == 1 and pd.isna(date) and clean_number(filled[0]) is None:
            current = filled[0]
        elif pd.notna(date) and current and current not in accounts:
            accounts.append(current)
    if len(accounts) > 1:
        raise ValueError("This file has entries from several accounts: "
                         + ", ".join(accounts[:5])
                         + (" and more" if len(accounts) > 5 else "")
                         + ". Export the report again for the bank account only.")

def import_gl(source):
    df = read_any(source)
    date_col = pick(df, "date")
    desc_col = pick(df, "description") or _first(df, ["payee"])
    debit_col = _first(df, ["debit", "debit amount", "dr"])
    credit_col = _first(df, ["credit", "credit amount", "cr"])
    amount_col = pick(df, "amount")
    account_col = pick(df, "account")
    if debit_col is None and credit_col is None:
        debit_col, credit_col = _first(df, MONEY_IN), _first(df, MONEY_OUT)
        if debit_col and credit_col:
            # A register's Account column names the other side.
            account_col = None
    two_columns = debit_col is not None and credit_col is not None
    if date_col is None or desc_col is None or not (two_columns or amount_col):
        raise ValueError("GL file needs a date and a description column, and either debit "
                         "and credit columns or one amount column. I found: "
                         + ", ".join(c for c in df.columns if c))
    out = pd.DataFrame()
    out["date"] = parse_dates(df[date_col])
    _check_one_account(df, out["date"])
    out["description"] = _descriptions(df)
    if two_columns:
        out["debit"] = df[debit_col].apply(clean_number).fillna(0)
        out["credit"] = df[credit_col].apply(clean_number).fillna(0)
    else:
        # One amount column for a bank account: money in is plus,
        # money out is minus.
        amount = df[amount_col].apply(clean_number).astype(float).fillna(0)
        out["debit"] = amount.clip(lower=0)
        out["credit"] = -amount.clip(upper=0)
    out["account"] = df[account_col].astype(str).str.strip().replace("", "Cash") if account_col else "Cash"
    out = out.dropna(subset=["date"])
    out = out[(out["debit"] != 0) | (out["credit"] != 0)]
    if out.empty:
        raise ValueError("I could not read any entries in the GL file. "
                         "Check that each row has a date and a debit or credit amount.")
    return out.sort_values("date").reset_index(drop=True)

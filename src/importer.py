import csv
import io
import re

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

def find_header_row(raw):
    for i in range(min(15, len(raw))):
        row = [str(v).strip().lower() for v in raw.iloc[i].tolist()]
        has_date = any(v in ALIASES["date"] for v in row)
        has_money = any(v in ALIASES["amount"] + ALIASES["debit"] for v in row)
        if has_date and has_money:
            return i
    raise ValueError("I could not find the heading row. Headings I saw: "
                     + ", ".join(str(v) for v in raw.iloc[0].tolist()))

def _read_rows(source):
    """Every row of the CSV as text. Bank exports often start with
    short title lines; pandas sizes the table from the first line
    and drops the wider rows below it, so rows are padded here."""
    if hasattr(source, "read"):
        data = source.read()
    else:
        with open(source, "rb") as f:
            data = f.read()
    if isinstance(data, bytes):
        try:
            data = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            data = data.decode("cp1252", errors="replace")
    rows = [r for r in csv.reader(io.StringIO(data, newline=""))
            if any(c.strip() for c in r)]
    if not rows:
        raise ValueError("That file is empty.")
    width = max(len(r) for r in rows)
    return pd.DataFrame([r + [""] * (width - len(r)) for r in rows], dtype=str)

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

def import_gl(source):
    df = read_any(source)
    date_col = pick(df, "date")
    desc_col = pick(df, "description")
    debit_col = pick(df, "debit")
    credit_col = pick(df, "credit")
    account_col = pick(df, "account")
    if date_col is None or desc_col is None or debit_col is None or credit_col is None:
        raise ValueError("GL file needs date, description, debit and credit columns. I found: "
                         + ", ".join(df.columns))
    out = pd.DataFrame()
    out["date"] = parse_dates(df[date_col])
    out["description"] = df[desc_col].astype(str).str.strip()
    out["debit"] = df[debit_col].apply(clean_number).fillna(0)
    out["credit"] = df[credit_col].apply(clean_number).fillna(0)
    out["account"] = df[account_col].astype(str).str.strip().replace("", "Cash") if account_col else "Cash"
    out = out.dropna(subset=["date"])
    out = out[(out["debit"] != 0) | (out["credit"] != 0)]
    if out.empty:
        raise ValueError("I could not read any entries in the GL file. "
                         "Check that each row has a date and a debit or credit amount.")
    return out.sort_values("date").reset_index(drop=True)

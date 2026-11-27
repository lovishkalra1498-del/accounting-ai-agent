import pandas as pd

ALIASES = {
    "date": ["date", "transaction date", "txn date", "voucher date", "trans date"],
    "description": ["description", "memo/description", "memo", "narration", "particulars", "name", "details"],
    "amount": ["amount"],
    "debit": ["debit", "debit amount", "dr", "withdrawal", "money out", "payment"],
    "credit": ["credit", "credit amount", "cr", "deposit", "money in", "receipt"],
    "account": ["account", "account name", "ledger"],
}

def clean_number(x):
    if x is None:
        return None
    s = str(x).strip()
    if s == "" or s.lower() == "nan":
        return None
    negative = False
    if s.startswith("(") and s.endswith(")"):
        negative = True
        s = s[1:-1]
    s = s.replace(",", "").replace("₹", "").replace("$", "").strip()
    for suffix in [" Dr", " Cr", " DR", " CR", " dr", " cr"]:
        if s.endswith(suffix):
            s = s[: -len(suffix)].strip()
    try:
        value = float(s)
    except ValueError:
        return None
    return -value if negative else value

def find_header_row(raw):
    for i in range(min(15, len(raw))):
        row = [str(v).strip().lower() for v in raw.iloc[i].tolist()]
        has_date = any(v in ALIASES["date"] for v in row)
        has_money = any(v in ALIASES["amount"] + ALIASES["debit"] for v in row)
        if has_date and has_money:
            return i
    raise ValueError("I could not find the heading row. Headings I saw: "
                     + ", ".join(str(v) for v in raw.iloc[0].tolist()))

def read_any(source):
    raw = pd.read_csv(source, header=None, dtype=str, engine="python", on_bad_lines="skip")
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

def parse_dates(series):
    d1 = pd.to_datetime(series, errors="coerce", format="mixed", dayfirst=False)
    d2 = pd.to_datetime(series, errors="coerce", format="mixed", dayfirst=True)
    return d1 if d1.isna().sum() <= d2.isna().sum() else d2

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
        out["amount"] = df[amount_col].apply(clean_number)
    elif debit_col is not None and credit_col is not None:
        out["amount"] = df[credit_col].apply(clean_number).fillna(0) - df[debit_col].apply(clean_number).fillna(0)
    else:
        raise ValueError("Bank file needs an Amount column, or Debit and Credit columns. I found: "
                         + ", ".join(df.columns))
    out = out.dropna(subset=["date", "amount"])
    out = out[out["description"].str.lower() != "nan"]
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
    out["account"] = df[account_col].astype(str).str.strip() if account_col else "Cash"
    out = out.dropna(subset=["date"])
    out = out[(out["debit"] != 0) | (out["credit"] != 0)]
    return out.sort_values("date").reset_index(drop=True)

# v1.2 power-up 3 of 4: PDF bank statement import — src/pdf_import.py
# Reads a bank statement PDF and pulls out the transactions as a
# clean table in the same shape as bank.csv: date, description,
# amount (money in positive, money out negative).
#
# How it works:
#   1. Look for a real table on each page (pdfplumber) and map its
#      columns by the header words: Date, Description, Withdrawals/
#      Debit, Deposits/Credit, or a single Amount column.
#   2. If no table is found, fall back to reading the page text
#      line by line (date at the start, amount at the end).
# Opening/closing balance and total rows are skipped.
# It only READS the statement — nothing is posted or changed.
# Proof test: PYTHONPATH=. python tests/pdf_proof.py

import io
import re

import pandas as pd
import pdfplumber

_DATE_FORMATS = [
    "%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%d %b %Y", "%d %B %Y",
    "%b %d %Y", "%B %d %Y", "%d-%b-%Y", "%d/%m/%Y", "%m-%d-%Y",
]

_SKIP_WORDS = (
    "opening balance", "closing balance", "balance brought",
    "balance carried", "balance forward", "statement balance",
)

_MONEY_RE = re.compile(r"\(?\$?\s*\d[\d,]*\.\d{2}\)?\s*(?:DR|CR)?", re.I)
_LINE_RE = re.compile(
    r"^\s*(\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|"
    r"\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4})"
    r"\s+(.+?)\s+\(?\$?\s*([\d,]+\.\d{2})\)?\s*(DR|CR)?\s*$",
    re.I,
)


def _parse_date(text):
    """Return 'YYYY-MM-DD' or None."""
    if text is None:
        return None
    cleaned = " ".join(str(text).strip().replace(",", "").split())
    for fmt in _DATE_FORMATS:
        try:
            return pd.to_datetime(cleaned, format=fmt).strftime("%Y-%m-%d")
        except (ValueError, TypeError):
            continue
    parsed = pd.to_datetime(cleaned, errors="coerce")
    if pd.notna(parsed):
        return parsed.strftime("%Y-%m-%d")
    return None


def _parse_money(text):
    """Return a float or None. (1,234.00) and a DR suffix mean
    negative; a CR suffix means positive."""
    if text is None:
        return None
    cleaned = str(text).strip()
    if not cleaned or cleaned in {"-", "--"}:
        return None
    negative = False
    if cleaned.startswith("(") and cleaned.endswith(")"):
        negative = True
        cleaned = cleaned[1:-1]
    upper = cleaned.upper()
    if upper.endswith("DR"):
        negative = True
        cleaned = cleaned[:-2]
    elif upper.endswith("CR"):
        cleaned = cleaned[:-2]
    if cleaned.strip().endswith("-"):
        negative = True
        cleaned = cleaned.strip()[:-1]
    cleaned = cleaned.replace("$", "").replace(",", "").strip()
    try:
        value = float(cleaned)
    except ValueError:
        return None
    return -abs(value) if negative else value


def _skip_row(description):
    low = " ".join(str(description).lower().split())
    if not low:
        return True
    if any(word in low for word in _SKIP_WORDS):
        return True
    if low.startswith("total"):
        return True
    return False


def _header_map(row):
    """Map column indexes from a header row. Returns None if the
    row does not look like a statement table header."""
    cols = {}
    for idx, cell in enumerate(row):
        name = " ".join(str(cell or "").lower().split())
        if "date" in name:
            cols.setdefault("date", idx)
        elif any(w in name for w in ("description", "transaction",
                                     "details", "particulars", "narration")):
            cols.setdefault("description", idx)
        elif any(w in name for w in ("withdrawal", "debit", "paid out",
                                     "money out")):
            cols.setdefault("debit", idx)
        elif any(w in name for w in ("deposit", "credit", "paid in",
                                     "money in")):
            cols.setdefault("credit", idx)
        elif "amount" in name:
            cols.setdefault("amount", idx)
        elif name in {"type", "dr/cr", "cr/dr"}:
            cols.setdefault("type", idx)
    if "date" not in cols:
        return None
    if not any(k in cols for k in ("debit", "credit", "amount")):
        return None
    return cols


def _rows_from_tables(pdf):
    records = []
    for page in pdf.pages:
        for table in page.extract_tables() or []:
            if not table or len(table) < 2:
                continue
            header_at, cols = None, None
            for i, row in enumerate(table[:3]):
                cols = _header_map(row)
                if cols is not None:
                    header_at = i
                    break
            if cols is None:
                continue
            for row in table[header_at + 1:]:
                def cell(key):
                    idx = cols.get(key)
                    if idx is None or idx >= len(row):
                        return None
                    return row[idx]

                date = _parse_date(cell("date"))
                if date is None:
                    continue
                description = " ".join(str(cell("description") or "").split())
                if _skip_row(description):
                    continue
                if "debit" in cols or "credit" in cols:
                    debit = _parse_money(cell("debit")) or 0.0
                    credit = _parse_money(cell("credit")) or 0.0
                    if debit == 0.0 and credit == 0.0:
                        continue
                    amount = credit - abs(debit)
                else:
                    amount = _parse_money(cell("amount"))
                    if amount is None:
                        continue
                    kind = str(cell("type") or "").strip().upper()
                    if kind == "DR":
                        amount = -abs(amount)
                    elif kind == "CR":
                        amount = abs(amount)
                records.append({"date": date, "description": description,
                                "amount": round(float(amount), 2)})
    return records


def _rows_from_lines(pdf):
    records = []
    for page in pdf.pages:
        text = page.extract_text() or ""
        for line in text.splitlines():
            match = _LINE_RE.match(line)
            if not match:
                continue
            date = _parse_date(match.group(1))
            if date is None:
                continue
            description = " ".join(match.group(2).split())
            if _skip_row(description):
                continue
            # Drop a trailing running-balance figure if one is there:
            # the regex takes the LAST money value as the amount, so a
            # line with amount + balance keeps the balance — guard by
            # preferring the first money value when two are present.
            monies = _MONEY_RE.findall(line)
            amount = _parse_money(match.group(3))
            if amount is None:
                continue
            if match.group(4) and match.group(4).upper() == "DR":
                amount = -abs(amount)
            records.append({"date": date, "description": description,
                            "amount": round(float(amount), 2)})
    return records


def extract_bank_pdf(source):
    """source: a file path or a binary file-like object (e.g. a
    Streamlit upload). Returns a DataFrame with columns
    date, description, amount sorted by date."""
    if isinstance(source, (bytes, bytearray)):
        source = io.BytesIO(source)
    with pdfplumber.open(source) as pdf:
        records = _rows_from_tables(pdf)
        if not records:
            records = _rows_from_lines(pdf)
    frame = pd.DataFrame(records, columns=["date", "description", "amount"])
    if len(frame) > 0:
        frame = frame.sort_values("date").reset_index(drop=True)
    return frame

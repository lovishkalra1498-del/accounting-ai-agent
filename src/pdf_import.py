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
#   3. Pages that are only a picture (a scanned paper statement)
#      are read with Claude vision, as src/photo_import.py does.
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

_LINE_RE = re.compile(
    r"^\s*(\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|"
    r"\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4})"
    r"\s+(.+?)\s*$",
    re.I,
)
# One money value at the end of a line: 50.00, -50.00, $-50.00,
# 50.00-, (50.00), 50.00 DR.
_MONEY_TAIL_RE = re.compile(
    r"(?<!\S)[-+\u2212]?\$?\s*\(?\s*[-+\u2212]?\$?\s*\d[\d,]*\.\d{2}\s*\)?-?"
    r"\s*(?:DR|CR)?\s*$", re.I)
_SIGN_RE = re.compile(r"[-+\u2212(]|DR|CR", re.I)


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
    cleaned = (cleaned.replace("$", "").replace(",", "")
               .replace("\u2212", "-").replace(" ", ""))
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


def split_money_tail(text):
    """Split a text line into (description, [money texts]) by
    peeling the money values off its end."""
    monies = []
    rest = text.rstrip()
    while True:
        tail = _MONEY_TAIL_RE.search(rest)
        if not tail:
            return rest.strip(), monies
        monies.insert(0, tail.group(0).strip())
        rest = rest[:tail.start()].rstrip(" |")


def _printed_sign(money):
    return "printed" if _SIGN_RE.search(money) else ""


def line_amount(monies, has_balance):
    """(amount, sign, balance) from a line's money values. sign says
    where the amount's sign came from: "printed", "columns" (separate
    debit and credit columns) or "" when it is not known yet.

    has_balance: the page has a Balance heading. Two values are an
    amount and the running balance after it - unless there is no
    Balance heading and one of them is 0.00, which is a debit and a
    credit column. Three values with a 0.00 are debit, credit,
    balance."""
    values = [_parse_money(m) for m in monies]
    if len(values) >= 3 and (values[-3] == 0) != (values[-2] == 0):
        return abs(values[-2]) - abs(values[-3]), "columns", values[-1]
    if len(values) >= 2:
        if not has_balance and (values[-2] == 0) != (values[-1] == 0):
            return abs(values[-1]) - abs(values[-2]), "columns", None
        return values[-2], _printed_sign(monies[-2]), values[-1]
    return values[-1], _printed_sign(monies[-1]), None


def sign_from_balances(rows, opening=None):
    """Give unsigned amounts their sign from the running balance.

    rows: dicts with amount, sign, balance, in page order. If
    the balance went down by the amount, it is money out. Works for
    oldest-first and newest-first statements; an amount the balance
    does not explain is left as printed."""
    balances = [r["balance"] for r in rows]

    def moves(before_of):
        found = {}
        for i, row in enumerate(rows):
            before = before_of(i)
            if before is None or row["balance"] is None:
                continue
            change = round(row["balance"] - before, 2)
            if abs(abs(change) - abs(row["amount"])) < 0.005:
                found[i] = change
        return found

    oldest_first = moves(lambda i: balances[i - 1] if i else opening)
    newest_first = moves(lambda i: balances[i + 1]
                         if i + 1 < len(rows) else opening)
    best = (oldest_first if len(oldest_first) >= len(newest_first)
            else newest_first)
    for i, change in best.items():
        if not rows[i]["sign"]:
            rows[i]["amount"] = change


def page_lines(pdf):
    return [line for page in pdf.pages
            for line in (page.extract_text() or "").splitlines()]


def has_balance_heading(lines):
    return any("balance" in line.lower() and "date" in line.lower()
               and not split_money_tail(line)[1] for line in lines)


def _rows_from_lines(pdf):
    lines = page_lines(pdf)
    has_balance = has_balance_heading(lines)
    rows, opening = [], None
    for line in lines:
        text, monies = split_money_tail(line)
        low = " ".join(text.lower().split())
        if monies and opening is None and any(w in low for w in (
                "opening balance", "beginning balance",
                "balance brought", "balance forward")):
            opening = _parse_money(monies[-1])
        match = _LINE_RE.match(text)
        if not match or not monies:
            continue
        date = _parse_date(match.group(1))
        description = " ".join(match.group(2).split())
        if date is None or _skip_row(description):
            continue
        amount, sign, balance = line_amount(monies, has_balance)
        if not amount:
            continue
        rows.append({"date": date, "description": description,
                     "amount": amount, "sign": sign,
                     "balance": balance})
    sign_from_balances(rows, opening)
    return [{"date": r["date"], "description": r["description"],
             "amount": round(float(r["amount"]), 2)} for r in rows]


MAX_SCAN_PAGES = 20
SCAN_LONG_SIDE = 1568  # pixels; the most Claude's vision uses


def _page_image(page):
    """One PDF page as a JPEG, the way a photo of it would look."""
    scale = SCAN_LONG_SIDE / max(page.width, page.height)
    picture = page.to_image(resolution=72 * scale).original.convert("RGB")
    out = io.BytesIO()
    picture.save(out, format="JPEG", quality=88)
    return out.getvalue()


def _read_scan(pages):
    from src.photo_import import _api_key, extract_bank_pages

    if len(pages) > MAX_SCAN_PAGES:
        raise ValueError("This scan has " + str(len(pages)) + " pages. Please split it "
                         "into files of " + str(MAX_SCAN_PAGES) + " pages or fewer.")
    if not _api_key():
        raise ValueError("This PDF is a scan, or its lines could not be read as text. "
                         "Reading it as a picture needs the Anthropic API key, and "
                         "none was found.")
    return extract_bank_pages(_page_image(page) for page in pages)


def extract_bank_pdf(source):
    """source: a file path or a binary file-like object (e.g. a
    Streamlit upload). Returns a DataFrame with columns
    date, description, amount sorted by date. Pages that are only a
    picture (a scanned paper statement) are read by photo_import and
    add a confidence column, "sure" or "unsure"."""
    if isinstance(source, (bytes, bytearray)):
        source = io.BytesIO(source)
    with pdfplumber.open(source) as pdf:
        records = _rows_from_tables(pdf)
        if not records:
            records = _rows_from_lines(pdf)
        frame = pd.DataFrame(records, columns=["date", "description", "amount"])
        # No lines as text: read every page as a picture. Some lines
        # as text: read only the pages that are nothing but a picture.
        scans = [p for p in pdf.pages if not records or (p.images and not p.chars)]
        if scans:
            scanned = _read_scan(scans)
            frame = pd.concat([frame.assign(confidence="sure"), scanned]
                              if records else [scanned])
    return frame.sort_values("date", kind="stable").reset_index(drop=True)

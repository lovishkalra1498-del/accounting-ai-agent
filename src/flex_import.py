# Flexible import for the GL cash file and the recurring tasks file:
# reads a photo or scan (Claude vision) or a PDF (pdfplumber) and
# returns the standard tables the rest of the app already uses -
#   GL:        date, description, debit, credit, account
#   Recurring: item, type, monthly_amount, account_debit, account_credit
#   Bills:     date, party, invoice_no, amount
#   Payments:  date, party, reference, amount
# The bank file does not need this module: its photo/PDF readers are
# src/photo_import.py and src/pdf_import.py.
#
# These functions only READ the file. Nothing is matched, posted or
# saved here: the app shows the extracted table so the accountant
# checks every number before anything is used. AI drafts, the
# accountant decides.
import base64
import io
import os
import re

import pandas as pd
import pdfplumber
from dotenv import load_dotenv

load_dotenv()


def _api_key():
    key = os.getenv("ANTHROPIC_API_KEY")
    if key:
        return key
    try:
        import streamlit as st

        return st.secrets["ANTHROPIC_API_KEY"]
    except Exception:
        return None


_MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


def _read_image(source):
    """Accept bytes, a path, or an uploaded file; return (bytes, media_type)."""
    name = ""
    data = None
    if isinstance(source, (bytes, bytearray)):
        data = bytes(source)
    elif isinstance(source, (str, os.PathLike)):
        name = str(source)
        with open(source, "rb") as f:
            data = f.read()
    else:
        name = getattr(source, "name", "") or ""
        mime = getattr(source, "type", "") or ""
        if mime in _MEDIA_TYPES.values():
            if hasattr(source, "getvalue"):
                return source.getvalue(), mime
            return source.read(), mime
        if hasattr(source, "getvalue"):
            data = source.getvalue()
        elif hasattr(source, "read"):
            data = source.read()
    if data is None:
        raise ValueError("Could not read the uploaded photo.")
    ext = os.path.splitext(name)[1].lower()
    if ext in _MEDIA_TYPES:
        return data, _MEDIA_TYPES[ext]
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return data, "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return data, "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return data, "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return data, "image/webp"
    raise ValueError("That file is not a photo I can read - please use a PNG or JPG image.")


def _vision_reply(source, prompt):
    """Send the image to Claude and return its reply text."""
    key = _api_key()
    if not key:
        raise ValueError("Photo reading needs the Anthropic API key, and none was found.")
    data, media_type = _read_image(source)
    import anthropic

    client = anthropic.Anthropic(api_key=key)
    resp = client.messages.create(
        model="claude-sonnet-5-5",
        max_tokens=2000,
        messages=[{
            "role": "user",
            "content": [
                {"type": "image",
                 "source": {"type": "base64", "media_type": media_type,
                            "data": base64.b64encode(data).decode("ascii")}},
                {"type": "text", "text": prompt},
            ],
        }],
    )
    for block in resp.content:
        if hasattr(block, "text"):
            return block.text
    return ""


def _csv_block(text, header_words):
    """Find the CSV block in Claude's reply: strip fences, then start
    at the first line that looks like the header row."""
    text = (text or "").strip()
    if text.startswith("```"):
        lines = [ln for ln in text.splitlines() if not ln.strip().startswith("```")]
        text = "\n".join(lines)
    for i, ln in enumerate(text.splitlines()):
        low = ln.lower()
        if all(w in low for w in header_words):
            return "\n".join(text.splitlines()[i:])
    return None


def _money(value):
    """One cell -> float or None. (1,234.00) means negative."""
    if value is None:
        return None
    s = str(value).strip()
    if not s or s.lower() in {"nan", "-", "--"}:
        return None
    negative = False
    if s.startswith("(") and s.endswith(")"):
        negative = True
        s = s[1:-1]
    s = s.replace("$", "").replace(",", "").strip()
    try:
        number = float(s)
    except ValueError:
        return None
    return -abs(number) if negative else number


def _money_col(series):
    return series.map(_money)


_DATE_FORMATS = [
    "%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%d %b %Y", "%d %B %Y",
    "%b %d %Y", "%B %d %Y", "%d-%b-%Y", "%d/%m/%Y", "%m-%d-%Y",
]


def _parse_date(text):
    """Return 'YYYY-MM-DD' or None."""
    if text is None:
        return None
    cleaned = " ".join(str(text).strip().replace(",", "").split())
    if not cleaned:
        return None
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


# ---------------------------------------------------------------- GL

GL_PROMPT = """Read this general ledger (cash book) page and extract every entry.

Reply with ONLY CSV text - no explanation, no markdown fences.
The first line must be exactly:
date,description,debit,credit,account
Then one line per entry:
- date as YYYY-MM-DD
- description exactly as printed, with no commas inside it
- debit as a plain number (no commas, no currency symbols), or blank
  if the entry has no debit
- credit as a plain number, or blank if the entry has no credit
- account: the ledger account name printed for the entry (for a cash
  book this is usually Cash); if no account is printed, write Cash

If the page shows one signed Amount column instead of Debit and
Credit columns, put a positive amount in debit and a negative
amount's value in credit. Skip headings, opening/closing balance
lines and totals - real entries only."""

_GL_RENAME = {"desc": "description", "details": "description",
              "narration": "description", "particulars": "description",
              "ledger": "account", "account name": "account",
              "dr": "debit", "cr": "credit"}


def _parse_gl_reply(text):
    csv_text = _csv_block(text, ["date", "debit"])
    if csv_text is None:
        csv_text = _csv_block(text, ["date", "amount"])
    if csv_text is None:
        raise ValueError("I could not find any GL entries in that photo. "
                         "Please try a clearer, straight-on photo.")
    df = pd.read_csv(io.StringIO(csv_text), dtype=str)
    df.columns = [str(c).strip().lower() for c in df.columns]
    df = df.rename(columns=_GL_RENAME)
    if "date" not in df.columns or "description" not in df.columns:
        raise ValueError("I could not read the GL entries cleanly from that photo. "
                         "Please try a clearer, straight-on photo.")
    out = pd.DataFrame()
    out["date"] = df["date"].map(_parse_date)
    out["description"] = df["description"].astype(str).str.strip()
    if "debit" in df.columns or "credit" in df.columns:
        out["debit"] = _money_col(df["debit"]) if "debit" in df.columns else None
        out["credit"] = _money_col(df["credit"]) if "credit" in df.columns else None
    elif "amount" in df.columns:
        amounts = _money_col(df["amount"])
        out["debit"] = [a if (a is not None and a >= 0) else 0.0 for a in amounts]
        out["credit"] = [-a if (a is not None and a < 0) else 0.0 for a in amounts]
    else:
        raise ValueError("I could not read the debit and credit amounts from that photo. "
                         "Please try a clearer, straight-on photo.")
    out["debit"] = pd.to_numeric(out["debit"], errors="coerce").fillna(0).abs()
    out["credit"] = pd.to_numeric(out["credit"], errors="coerce").fillna(0).abs()
    if "account" in df.columns:
        out["account"] = df["account"].astype(str).str.strip()
        out.loc[out["account"].isin(["", "nan", "None"]), "account"] = "Cash"
    else:
        out["account"] = "Cash"
    out = out.dropna(subset=["date"])
    out = out[out["description"].str.lower() != "nan"]
    out = out[(out["debit"] != 0) | (out["credit"] != 0)]
    out = out.sort_values("date").reset_index(drop=True)
    if out.empty:
        raise ValueError("I could not find any GL entries in that photo. "
                         "Please try a clearer, straight-on photo.")
    return out


def extract_gl_photo(source):
    """Read a photo of a GL / cash book page; return the GL table."""
    return _parse_gl_reply(_vision_reply(source, GL_PROMPT))


_GL_HEAD = {
    "date": ("date", "txn date", "transaction date", "voucher date"),
    "description": ("description", "narration", "particulars", "details", "memo"),
    "debit": ("debit", "debit amount", "dr", "withdrawal", "money out"),
    "credit": ("credit", "credit amount", "cr", "deposit", "money in"),
    "account": ("account", "account name", "ledger"),
}


def _map_header(cells, aliases):
    """Map column indexes for one table header row; None if it is not
    a header row for this table shape."""
    mapping = {}
    for idx, cell in enumerate(cells):
        word = " ".join(str(cell or "").strip().lower().split())
        for field, words in aliases.items():
            if word in words and field not in mapping:
                mapping[field] = idx
    return mapping


def _cell(row, idx):
    if idx is None or idx >= len(row):
        return None
    value = row[idx]
    return value.strip() if isinstance(value, str) else value


def _gl_records_from_tables(pdf):
    records = []
    for page in pdf.pages:
        for table in page.extract_tables() or []:
            rows = [[("" if c is None else str(c)) for c in row] for row in table]
            header_at = None
            mapping = None
            for i, row in enumerate(rows[:3]):
                m = _map_header(row, _GL_HEAD)
                if "date" in m and "description" in m and ("debit" in m or "credit" in m):
                    header_at, mapping = i, m
                    break
            if mapping is None:
                continue
            for row in rows[header_at + 1:]:
                date = _parse_date(_cell(row, mapping.get("date")))
                desc = _cell(row, mapping.get("description"))
                if date is None or not desc:
                    continue
                low = desc.lower()
                if any(w in low for w in ("opening balance", "closing balance", "total")):
                    continue
                debit = _parse_money(_cell(row, mapping.get("debit")))
                credit = _parse_money(_cell(row, mapping.get("credit")))
                debit = abs(debit) if debit is not None else 0.0
                credit = abs(credit) if credit is not None else 0.0
                if debit == 0 and credit == 0:
                    continue
                account = _cell(row, mapping.get("account")) or "Cash"
                records.append({"date": date, "description": desc,
                                "debit": debit, "credit": credit,
                                "account": account})
    return records


_GL_LINE_RE = re.compile(
    r"^\s*(\d{4}-\d{2}-\d{2}|\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|"
    r"\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4})"
    r"\s+(.+?)\s*$")
_MONEY_TAIL_RE = re.compile(r"\(?\$?\s*\d[\d,]*\.\d{2}\)?\s*(?:DR|CR)?\s*$", re.I)


def _gl_records_from_lines(pdf):
    records = []
    for page in pdf.pages:
        for line in (page.extract_text() or "").splitlines():
            m = _GL_LINE_RE.match(line)
            if not m:
                continue
            date = _parse_date(m.group(1))
            rest = m.group(2).strip()
            if date is None or not rest:
                continue
            monies = []
            while True:
                tail = _MONEY_TAIL_RE.search(rest)
                if not tail:
                    break
                monies.insert(0, tail.group(0))
                rest = rest[:tail.start()].rstrip(" |")
            if not monies:
                continue
            desc = rest.strip()
            low = desc.lower()
            if not desc or any(w in low for w in ("opening balance", "closing balance", "total")):
                continue
            values = [_parse_money(x) for x in monies]
            values = [v for v in values if v is not None]
            if not values:
                continue
            if len(values) >= 2:
                debit, credit = abs(values[-2]), abs(values[-1])
            else:
                v = values[0]
                debit, credit = (v, 0.0) if v >= 0 else (0.0, -v)
            if debit == 0 and credit == 0:
                continue
            records.append({"date": date, "description": desc,
                            "debit": debit, "credit": credit,
                            "account": "Cash"})
    return records


def extract_gl_pdf(source):
    """Read a GL / cash book PDF; return the GL table."""
    if isinstance(source, (bytes, bytearray)):
        source = io.BytesIO(source)
    with pdfplumber.open(source) as pdf:
        records = _gl_records_from_tables(pdf)
        if not records:
            records = _gl_records_from_lines(pdf)
    frame = pd.DataFrame(records,
                         columns=["date", "description", "debit", "credit", "account"])
    if frame.empty:
        raise ValueError("I could not find any GL entries in that PDF. "
                         "A PDF with a clear table works best, or upload the CSV instead.")
    return frame.sort_values("date").reset_index(drop=True)


# ---------------------------------------------------------- Recurring

RECURRING_PROMPT = """Read this list of recurring monthly accounting tasks and extract every task.

Reply with ONLY CSV text - no explanation, no markdown fences.
The first line must be exactly:
item,type,monthly_amount,account_debit,account_credit
Then one line per task:
- item: the task name exactly as printed, with no commas inside it
- type: the kind of task if printed (accrual, prepaid, depreciation
  and so on); if no type is printed, write Uploaded
- monthly_amount as a plain number (no commas, no currency symbols)
- account_debit: the account that gets debited, exactly as printed
- account_credit: the account that gets credited, exactly as printed

Skip headings and totals - real tasks only."""

_REC_RENAME = {"task": "item", "name": "item", "description": "item",
               "amount": "monthly_amount", "monthly amount": "monthly_amount",
               "debit account": "account_debit", "debit": "account_debit",
               "credit account": "account_credit", "credit": "account_credit"}


def _parse_recurring_reply(text):
    csv_text = _csv_block(text, ["item", "amount"])
    if csv_text is None:
        csv_text = _csv_block(text, ["item", "account_debit"])
    if csv_text is None:
        raise ValueError("I could not find any recurring tasks in that photo. "
                         "Please try a clearer, straight-on photo.")
    df = pd.read_csv(io.StringIO(csv_text), dtype=str)
    df.columns = [str(c).strip().lower() for c in df.columns]
    df = df.rename(columns=_REC_RENAME)
    needed = {"item", "monthly_amount", "account_debit", "account_credit"}
    if not needed.issubset(df.columns):
        raise ValueError("I could not read the recurring tasks cleanly from that photo - "
                         "each task needs a name, a monthly amount, a debit account "
                         "and a credit account.")
    out = pd.DataFrame()
    out["item"] = df["item"].astype(str).str.strip()
    out["type"] = (df["type"].astype(str).str.strip() if "type" in df.columns
                   else "Uploaded")
    out.loc[out["type"].isin(["", "nan", "None"]), "type"] = "Uploaded"
    out["monthly_amount"] = _money_col(df["monthly_amount"])
    out["account_debit"] = df["account_debit"].astype(str).str.strip()
    out["account_credit"] = df["account_credit"].astype(str).str.strip()
    out = out.dropna(subset=["monthly_amount"])
    out = out[out["item"].str.lower() != "nan"]
    out = out[out["item"] != ""]
    out = out.reset_index(drop=True)
    if out.empty:
        raise ValueError("I could not find any recurring tasks in that photo. "
                         "Please try a clearer, straight-on photo.")
    return out


def extract_recurring_photo(source):
    """Read a photo of a recurring-tasks list; return the tasks table."""
    return _parse_recurring_reply(_vision_reply(source, RECURRING_PROMPT))


_REC_HEAD = {
    "item": ("item", "task", "name", "description"),
    "type": ("type", "kind"),
    "monthly_amount": ("monthly_amount", "monthly amount", "amount"),
    "account_debit": ("account_debit", "debit account", "account debit", "debit"),
    "account_credit": ("account_credit", "credit account", "account credit", "credit"),
}


def _rec_records_from_tables(pdf):
    records = []
    for page in pdf.pages:
        for table in page.extract_tables() or []:
            rows = [[("" if c is None else str(c)) for c in row] for row in table]
            header_at = None
            mapping = None
            for i, row in enumerate(rows[:3]):
                m = _map_header(row, _REC_HEAD)
                if "item" in m and "monthly_amount" in m and (
                        "account_debit" in m or "account_credit" in m):
                    header_at, mapping = i, m
                    break
            if mapping is None:
                continue
            for row in rows[header_at + 1:]:
                item = _cell(row, mapping.get("item"))
                amount = _parse_money(_cell(row, mapping.get("monthly_amount")))
                if not item or amount is None:
                    continue
                if "total" in item.lower():
                    continue
                records.append({
                    "item": item,
                    "type": _cell(row, mapping.get("type")) or "Uploaded",
                    "monthly_amount": amount,
                    "account_debit": _cell(row, mapping.get("account_debit")) or "",
                    "account_credit": _cell(row, mapping.get("account_credit")) or "",
                })
    return records


def _rec_records_from_lines(pdf):
    """Fallback for simple comma-separated task lists typed into a PDF."""
    records = []
    for page in pdf.pages:
        for line in (page.extract_text() or "").splitlines():
            parts = [p.strip() for p in line.split(",")]
            if len(parts) < 4:
                continue
            amount_at = None
            for i in range(1, len(parts) - 1):
                if _parse_money(parts[i]) is not None:
                    amount_at = i
                    break
            if amount_at is None:
                continue
            if amount_at + 2 > len(parts) - 1:
                continue
            item = ", ".join(p for p in parts[:amount_at] if p)
            debit = parts[amount_at + 1]
            credit = parts[amount_at + 2]
            if not item or not debit or not credit:
                continue
            if "item" in item.lower() and "amount" in line.lower():
                continue
            records.append({
                "item": item, "type": "Uploaded",
                "monthly_amount": _parse_money(parts[amount_at]),
                "account_debit": debit, "account_credit": credit,
            })
    return records


def extract_recurring_pdf(source):
    """Read a recurring-tasks PDF; return the tasks table."""
    if isinstance(source, (bytes, bytearray)):
        source = io.BytesIO(source)
    with pdfplumber.open(source) as pdf:
        records = _rec_records_from_tables(pdf)
        if not records:
            records = _rec_records_from_lines(pdf)
    frame = pd.DataFrame(
        records,
        columns=["item", "type", "monthly_amount", "account_debit", "account_credit"])
    if frame.empty:
        raise ValueError("I could not find any recurring tasks in that PDF. "
                         "A PDF with a clear table works best, or upload the CSV instead.")
    return frame.reset_index(drop=True)

# ------------------------------------------------------------------
# AP/AR lists: bills / invoices (date, party, invoice_no, amount)
# and payments (date, party, reference, amount). A photo or PDF of
# either list becomes the same table the CSV would have given.
# ------------------------------------------------------------------

_BILLS_PROMPT = (
    "This image shows a list of bills or invoices (accounts payable / "
    "receivable). Read EVERY row and reply with CSV text only - no "
    "explanations, no markdown fences. Use exactly this header line "
    "first:\n"
    "date,party,invoice_no,amount\n"
    "Rules:\n"
    "- date as YYYY-MM-DD.\n"
    "- party is the vendor or customer name, copied exactly; remove "
    "any comma inside a name.\n"
    "- invoice_no is the invoice or bill number exactly as shown "
    "(keep letters and dashes, e.g. INV-1001). If a row shows no "
    "number, leave it empty.\n"
    "- amount is the bill total as a plain number: no currency "
    "symbols, no commas (write 1200 or 845.50).\n"
    "- One line per bill, in the order shown. If you cannot read a "
    "value, leave it empty rather than guessing."
)

_PAYMENTS_PROMPT = (
    "This image shows a list of payments. Read EVERY row and reply "
    "with CSV text only - no explanations, no markdown fences. Use "
    "exactly this header line first:\n"
    "date,party,reference,amount\n"
    "Rules:\n"
    "- date as YYYY-MM-DD.\n"
    "- party is the vendor or customer name, copied exactly; remove "
    "any comma inside a name.\n"
    "- reference is the invoice number the payment was applied to, "
    "exactly as shown (e.g. INV-1001 or PAY-2211). If a payment shows "
    "no invoice reference, leave it empty.\n"
    "- amount is the amount paid as a plain number: no currency "
    "symbols, no commas (write 1200 or 845.50).\n"
    "- One line per payment, in the order shown. If you cannot read "
    "a value, leave it empty rather than guessing."
)


def _clean_no(value):
    """Invoice numbers read from a PDF table can arrive as 1001.0 -
    hand back the plain number. Letters and dashes are kept."""
    text = str(value or "").strip()
    if re.fullmatch(r"\d+\.0", text):
        text = text[:-2]
    return text


def _parse_apar_reply(text, number_col):
    csv_text = _csv_block(text, ["date", "party", number_col, "amount"])
    if csv_text is None:
        raise ValueError(
            "I could not read that photo. Please try a clearer, "
            "straight-on photo of the list."
        )
    df = pd.read_csv(io.StringIO(csv_text), dtype=str)
    df.columns = [str(c).strip().lower() for c in df.columns]
    if ("date" not in df.columns or number_col not in df.columns
            or "amount" not in df.columns):
        raise ValueError(
            "I could not read that photo cleanly. Please try a "
            "clearer, straight-on photo of the list."
        )
    out = pd.DataFrame()
    out["date"] = df["date"].map(_parse_date)
    if "party" in df.columns:
        out["party"] = df["party"].astype(str).str.strip()
        out["party"] = out["party"].replace("nan", "")
    else:
        out["party"] = ""
    out[number_col] = df[number_col].map(_clean_no)
    out["amount"] = df["amount"].map(_parse_money)
    out = out.dropna(subset=["date", "amount"])
    out["amount"] = out["amount"].abs()
    out = out.sort_values("date").reset_index(drop=True)
    if out.empty:
        raise ValueError(
            "I could not read any rows from that photo. Please try a "
            "clearer, straight-on photo of the list."
        )
    return out


def extract_bills_photo(source):
    """Photo of a bills / invoices list -> DataFrame with columns
    date, party, invoice_no, amount."""
    return _parse_apar_reply(_vision_reply(source, _BILLS_PROMPT),
                             "invoice_no")


def extract_payments_photo(source):
    """Photo of a payments list -> DataFrame with columns
    date, party, reference, amount."""
    return _parse_apar_reply(_vision_reply(source, _PAYMENTS_PROMPT),
                             "reference")


_BILLS_HEAD = {
    "date": ("date", "txn date", "bill date", "invoice date"),
    "party": ("party", "vendor", "customer", "name", "supplier",
              "payee", "client"),
    "invoice_no": ("invoice_no", "invoice no", "invoice",
                   "invoice number", "bill_no", "bill no", "bill",
                   "number", "no", "doc no"),
    "amount": ("amount", "total", "amount due", "balance",
               "invoice amount", "bill amount"),
}

_PAYMENTS_HEAD = {
    "date": ("date", "txn date", "payment date"),
    "party": ("party", "vendor", "customer", "name", "supplier",
              "payee", "client"),
    "reference": ("reference", "ref", "invoice_no", "invoice no",
                  "invoice", "invoice number", "applied to",
                  "payment ref", "doc no"),
    "amount": ("amount", "total", "paid", "payment", "amount paid"),
}


def _apar_records_from_tables(pdf, aliases, number_col):
    records = []
    for page in pdf.pages:
        for table in page.extract_tables() or []:
            rows = [[("" if c is None else str(c)) for c in row]
                    for row in table]
            header_at = None
            mapping = None
            for i, row in enumerate(rows[:3]):
                m = _map_header(row, aliases)
                if "date" in m and "amount" in m and number_col in m:
                    header_at, mapping = i, m
                    break
            if mapping is None:
                continue
            for row in rows[header_at + 1:]:
                date = _parse_date(_cell(row, mapping.get("date")))
                amount = _parse_money(_cell(row, mapping.get("amount")))
                if date is None or amount is None:
                    continue
                records.append({
                    "date": date,
                    "party": _cell(row, mapping.get("party")) or "",
                    number_col: _clean_no(
                        _cell(row, mapping.get(number_col))),
                    "amount": abs(amount),
                })
    return records


def _apar_records_from_lines(pdf, number_col):
    records = []
    for page in pdf.pages:
        for line in (page.extract_text() or "").splitlines():
            line = line.strip()
            if not line:
                continue
            if line.count(",") >= 3:
                first, _, rest = line.partition(",")
                date = _parse_date(first)
                if date is None:
                    continue
                head, _, tail = rest.rpartition(",")
                amount = _parse_money(tail)
                if amount is None:
                    continue
                party, _, number = head.rpartition(",")
                records.append({
                    "date": date,
                    "party": party.strip(),
                    number_col: _clean_no(number),
                    "amount": abs(amount),
                })
                continue
            m = _GL_LINE_RE.match(line)
            if not m:
                continue
            date = _parse_date(m.group(1))
            rest = m.group(2).strip()
            if date is None or not rest:
                continue
            tail = _MONEY_TAIL_RE.search(rest)
            if not tail:
                continue
            amount = _parse_money(tail.group(0))
            if amount is None:
                continue
            middle = rest[:tail.start()].strip(" ,")
            number = ""
            no_match = re.search(r"\b[A-Za-z]{2,}-?\d[\w-]*\b", middle)
            if no_match:
                number = no_match.group(0)
                party = (middle[:no_match.start()] + " "
                         + middle[no_match.end():]).strip(" ,")
            else:
                party = middle
            records.append({
                "date": date,
                "party": " ".join(party.split()),
                number_col: _clean_no(number),
                "amount": abs(amount),
            })
    return records


def _extract_apar_pdf(source, aliases, number_col, label):
    if isinstance(source, (bytes, bytearray)):
        source = io.BytesIO(source)
    with pdfplumber.open(source) as pdf:
        records = _apar_records_from_tables(pdf, aliases, number_col)
        if not records:
            records = _apar_records_from_lines(pdf, number_col)
    frame = pd.DataFrame(
        records, columns=["date", "party", number_col, "amount"])
    if frame.empty:
        raise ValueError(
            "I could not find a " + label + " table (date, party, "
            + number_col + ", amount) in that PDF. A PDF with a "
            "clear table works best, or upload the CSV instead."
        )
    return frame.sort_values("date").reset_index(drop=True)


def extract_bills_pdf(source):
    """PDF of a bills / invoices list -> DataFrame with columns
    date, party, invoice_no, amount."""
    return _extract_apar_pdf(source, _BILLS_HEAD, "invoice_no", "bills")


def extract_payments_pdf(source):
    """PDF of a payments list -> DataFrame with columns
    date, party, reference, amount."""
    return _extract_apar_pdf(source, _PAYMENTS_HEAD, "reference",
                             "payments")

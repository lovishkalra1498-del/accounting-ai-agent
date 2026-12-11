# Invoice reader (v2.4 step 1): reads ONE supplier invoice /
# bill - a photo (PNG/JPG) or a PDF - with Claude vision and
# returns its key fields as a one-row DataFrame: vendor,
# invoice_no, date (YYYY-MM-DD), due_date (YYYY-MM-DD, or ""
# when the invoice shows no due date - terms are never guessed),
# total, tax (0.0 when no tax is shown), description (a few
# words saying what was bought) and confidence ("sure" /
# "unsure" - Claude marks the invoice "unsure" when any digit
# or letter was blurry or had to be guessed, so the accountant
# checks those fields first). Mirrors receipt_import.py: same
# _read_source magic-byte sniffing (an uploaded file's reported
# type is never trusted - a JPEG saved as .png broke the receipt
# reader in v1.9 until the bytes were sniffed), same _api_key()
# lookup, same model, same CSV-reply parsing.
#
# The invoice is only READ here. Nothing is matched, posted or
# saved: the app shows the extracted rows in a review table so
# the accountant checks and corrects every field against the
# paper before it is used. AI drafts, the accountant decides.
# Matching an invoice to a payment or a bank line is a later
# step, exactly as receipt pairing followed receipt reading.
#
# extract_invoice(source) returns (frame, error) - the tuple
# style voice.py and receipt_import.py use: (one-row DataFrame,
# "") on success, or (empty DataFrame with the standard
# columns, "reason") when anything goes wrong, so the app can
# show the reason instead of crashing.
import base64
import io
import os

import pandas as pd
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


COLUMNS = ["vendor", "invoice_no", "date", "due_date", "total",
           "tax", "description", "confidence"]

PROMPT = """Read this invoice and extract its key fields.

Reply with ONLY CSV text - no explanation, no markdown fences.
The first line must be exactly:
vendor,invoice_no,date,due_date,total,tax,description,confidence
Then exactly ONE line for the invoice:
- vendor: the supplier or company name exactly as printed,
  with no commas inside it
- invoice_no: the invoice number exactly as printed,
  or leave it empty if no invoice number is shown
- date as YYYY-MM-DD
- due_date: the payment due date as YYYY-MM-DD if one is
  printed on the invoice, or leave it empty if no due date
  is shown - do NOT work out a due date from payment terms
- total: the final amount owed as a plain number,
  no commas, no currency symbols, no thousands separators
- tax: the tax amount printed on the invoice as a plain number,
  or 0 if no tax is shown
- description: a few words saying what was bought, for example
  Office supplies or Team lunch, with no commas inside it
- confidence: the word sure if you read every character clearly,
  or the word unsure if any digit or letter was blurry, cut off,
  or you had to guess it"""

_MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".pdf": "application/pdf",
}


def _read_source(source):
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
        raise ValueError("Could not read the uploaded invoice.")
    if data[:4] == b"%PDF":
        return data, "application/pdf"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return data, "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return data, "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return data, "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return data, "image/webp"
    ext = os.path.splitext(name)[1].lower()
    if ext in _MEDIA_TYPES:
        return data, _MEDIA_TYPES[ext]
    raise ValueError("That file is not an invoice I can read - "
                     "please use a PNG or JPG photo, or a PDF.")


def _money(text):
    """Return a float, or None. Parentheses mean negative."""
    if text is None or (isinstance(text, float) and pd.isna(text)):
        return None
    cleaned = str(text).strip()
    negative = cleaned.startswith("(") and cleaned.endswith(")")
    cleaned = cleaned.replace("$", "").replace(",", "")
    cleaned = cleaned.replace("(", "").replace(")", "").strip()
    if not cleaned:
        return None
    try:
        value = float(cleaned)
    except ValueError:
        return None
    if pd.isna(value):
        return None
    return -abs(value) if negative else value


def _clean_text(value):
    """Return a stripped string; missing values (NaN) become "".

    An empty invoice_no or due_date in Claude's CSV reply comes
    back from read_csv as NaN - it must stay "" in the frame,
    never the text "nan" (the v1.9 receipt bug, where an empty
    tax cell turned into float NaN, is the same family).
    """
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return ""
    cleaned = str(value).strip()
    return "" if cleaned.lower() == "nan" else cleaned


def _parse_reply(text):
    """Turn Claude's CSV reply into the one-row invoice DataFrame."""
    text = text.strip()
    if text.startswith("```"):
        lines = [ln for ln in text.splitlines() if not ln.strip().startswith("```")]
        text = "\n".join(lines)
    start = None
    for i, ln in enumerate(text.splitlines()):
        low = ln.lower()
        if "vendor" in low and "total" in low:
            start = i
            break
    if start is None:
        raise ValueError("I could not find the invoice details in that file. "
                         "Please try a clearer, straight-on photo of the invoice.")
    csv_text = "\n".join(text.splitlines()[start:])
    df = pd.read_csv(io.StringIO(csv_text), dtype=str, keep_default_na=False)
    df.columns = [str(c).strip().lower() for c in df.columns]
    if not {"vendor", "date", "total"}.issubset(df.columns):
        raise ValueError("I could not read the invoice cleanly from that file. "
                         "Please try a clearer, straight-on photo of the invoice.")
    df = df.head(1).copy()
    for col in COLUMNS:
        if col not in df.columns:
            df[col] = "" if col != "tax" else 0
    df = df[COLUMNS]
    row = df.iloc[0]
    total = _money(row["total"])
    if total is None:
        raise ValueError("I could not read the total on that invoice. "
                         "Please try a clearer, straight-on photo of the invoice.")
    tax = _money(row["tax"])
    date = pd.to_datetime(_clean_text(row["date"]), errors="coerce")
    if pd.isna(date):
        raise ValueError("I could not read the date on that invoice. "
                         "Please try a clearer, straight-on photo of the invoice.")
    # Due date is optional: empty stays "", and a value that
    # cannot be parsed as a date is dropped to "" rather than
    # guessed at - the accountant can type the real one into
    # the review table.
    due_raw = _clean_text(row["due_date"])
    due = pd.to_datetime(due_raw, errors="coerce") if due_raw else None
    due_text = "" if due is None or pd.isna(due) else due.strftime("%Y-%m-%d")
    confidence = _clean_text(row["confidence"]).lower()
    df["vendor"] = _clean_text(row["vendor"])
    df["invoice_no"] = _clean_text(row["invoice_no"])
    df["date"] = date.strftime("%Y-%m-%d")
    df["due_date"] = due_text
    df["total"] = total
    df["tax"] = tax if tax is not None else 0.0
    df["description"] = _clean_text(row["description"])
    df["confidence"] = "unsure" if confidence == "unsure" else "sure"
    return df.reset_index(drop=True)


def _ask_claude(data, media_type):
    """Send the invoice to Claude vision; return its CSV reply text."""
    import anthropic

    client = anthropic.Anthropic(api_key=_api_key())
    if media_type == "application/pdf":
        block = {"type": "document",
                 "source": {"type": "base64", "media_type": media_type,
                            "data": base64.b64encode(data).decode("ascii")}}
    else:
        block = {"type": "image",
                 "source": {"type": "base64", "media_type": media_type,
                            "data": base64.b64encode(data).decode("ascii")}}
    resp = client.messages.create(
        model="claude-sonnet-5-5",
        max_tokens=1000,
        messages=[{
            "role": "user",
            "content": [block, {"type": "text", "text": PROMPT}],
        }],
    )
    text = ""
    for part in resp.content:
        if hasattr(part, "text"):
            text = part.text
            break
    return text


def extract_invoice(source):
    """Read one invoice photo or PDF; return (frame, error).

    On success: (one-row DataFrame with COLUMNS, "").
    On any problem: (empty DataFrame with COLUMNS, "reason").
    """
    empty = pd.DataFrame(columns=COLUMNS)
    if not _api_key():
        return empty, ("Invoice reading needs the Anthropic API key, "
                       "and none was found.")
    try:
        data, media_type = _read_source(source)
        text = _ask_claude(data, media_type)
        return _parse_reply(text), ""
    except ValueError as exc:
        return empty, str(exc)
    except Exception as exc:
        return empty, "Could not read this invoice: " + str(exc)

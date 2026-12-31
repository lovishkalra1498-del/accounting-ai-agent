# Photo bank statement import (v1.3 step 2): reads a photo or scan of a
# paper bank statement with Claude vision and returns the transactions as
# a DataFrame with columns date (YYYY-MM-DD), description, amount (money
# in positive, money out negative) and confidence ("sure" / "unsure" -
# Claude marks a row "unsure" when any digit or letter was blurry or had
# to be guessed, so the accountant checks those rows first), sorted by
# date. The first three columns are the same shape that
# pdf_import.extract_bank_pdf returns, so the rest of the app does not
# care where the numbers came from.
#
# The photo is only READ here. Nothing is matched, posted or saved: the
# app shows the extracted table so the accountant checks every number
# against the paper before it is used. AI drafts, the accountant decides.
import base64
import io
import os

import pandas as pd
from dotenv import load_dotenv

from src.ai_reply import READER_MAX_TOKENS, reply_text, sniff_media_type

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


PROMPT = """Read this bank statement image and extract every transaction.

Reply with ONLY CSV text - no explanation, no markdown fences.
The first line must be exactly:
date,description,amount,confidence
Then one line per transaction:
- date as YYYY-MM-DD
- description exactly as printed, in capitals if printed that way,
  with no commas inside it
- amount as a plain number: money IN positive, money OUT negative,
  no commas, no currency symbols, no thousands separators
- confidence: the word sure if you read every character of the row
  clearly, or the word unsure if any digit or letter was blurry,
  cut off, or you had to guess it

If the dates are printed without a year, take the year from the
statement period. If the image has no transactions, reply with only
the first line.

Skip opening balance and closing balance lines, totals, and any line
that is not a real transaction. If a row has separate Withdrawals and
Deposits columns, combine them into one signed amount."""

_MEDIA_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


def _read_source(source):
    """Accept bytes, a path, or an uploaded file; return (bytes, media_type)."""
    name = ""
    mime = ""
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
        if hasattr(source, "getvalue"):
            data = source.getvalue()
        elif hasattr(source, "read"):
            data = source.read()
    if data is None:
        raise ValueError("Could not read the uploaded photo.")
    # The bytes decide; the reported type and the file name are
    # only fallbacks for formats with no signature.
    sniffed = sniff_media_type(data)
    if sniffed in _MEDIA_TYPES.values():
        return data, sniffed
    if mime in _MEDIA_TYPES.values():
        return data, mime
    ext = os.path.splitext(name)[1].lower()
    if ext in _MEDIA_TYPES:
        return data, _MEDIA_TYPES[ext]
    raise ValueError("That file is not a photo I can read - please use a PNG or JPG image.")


class NoTransactions(ValueError):
    """The page was read, and it has no transactions on it."""


def _parse_reply(text):
    """Turn Claude's CSV reply into the standard transactions DataFrame."""
    text = text.strip()
    if text.startswith("```"):
        lines = [ln for ln in text.splitlines() if not ln.strip().startswith("```")]
        text = "\n".join(lines)
    start = None
    for i, ln in enumerate(text.splitlines()):
        low = ln.lower()
        if "date" in low and "amount" in low:
            start = i
            break
    if start is None:
        raise ValueError("I could not find any transactions in that photo. "
                         "Please try a clearer, straight-on photo of the statement.")
    if not any(ln.strip() for ln in text.splitlines()[start + 1:]):
        raise NoTransactions("I could not find any transactions in that photo. "
                             "Please try a clearer, straight-on photo of the statement.")
    csv_text = "\n".join(text.splitlines()[start:])
    df = pd.read_csv(io.StringIO(csv_text))
    df.columns = [str(c).strip().lower() for c in df.columns]
    df = df.rename(columns={"desc": "description", "details": "description",
                            "narration": "description", "particulars": "description"})
    if not {"date", "description", "amount"}.issubset(df.columns):
        raise ValueError("I could not read the transactions cleanly from that photo. "
                         "Please try a clearer, straight-on photo of the statement.")
    keep = ["date", "description", "amount"]
    if "confidence" in df.columns:
        keep.append("confidence")
    df = df[keep].copy()
    if "confidence" not in df.columns:
        df["confidence"] = "sure"
    df["confidence"] = (df["confidence"].astype(str).str.strip().str.lower()
                        .where(df["confidence"].astype(str).str.strip()
                               .str.lower() == "unsure", "sure"))
    amt = df["amount"].astype(str).str.strip()
    neg = amt.str.startswith("(") & amt.str.endswith(")")
    amt = amt.str.replace(r"[$,()]", "", regex=True)
    df["amount"] = pd.to_numeric(amt, errors="coerce")
    df.loc[neg, "amount"] = -df.loc[neg, "amount"].abs()
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df = df.dropna(subset=["date", "amount"])
    df["date"] = df["date"].dt.strftime("%Y-%m-%d")
    df["description"] = df["description"].astype(str).str.strip()
    df = df.sort_values("date").reset_index(drop=True)
    if df.empty:
        raise ValueError("I could not find any transactions in that photo. "
                         "Please try a clearer, straight-on photo of the statement.")
    return df


def extract_bank_pages(pages):
    """Read a scanned statement, one image (bytes) per page. A page
    with no transactions is passed over; a page that cannot be read
    stops the import, so no lines go missing without a word."""
    frames, hint = [], ""
    for number, page in enumerate(pages, start=1):
        try:
            frame = extract_bank_photo(page, hint)
        except NoTransactions:
            continue
        except ValueError as e:
            raise ValueError("Page " + str(number) + " of the scan: " + str(e)) from e
        frames.append(frame)
        dates = pd.concat(frames)["date"]
        # Later pages often print neither the year nor the period.
        hint = ("\n\nThis is a later page of a statement. The pages before it "
                "have dates from " + dates.min() + " to " + dates.max() + ".")
    if not frames:
        raise ValueError("I could not find any transactions in that scan. Please try "
                         "a clearer scan, or the PDF you download from the bank.")
    return (pd.concat(frames).sort_values("date", kind="stable")
            .reset_index(drop=True))


def extract_bank_photo(source, hint=""):
    """Read a statement photo with Claude vision; return the transactions."""
    key = _api_key()
    if not key:
        raise ValueError("Photo reading needs the Anthropic API key, and none was found.")
    data, media_type = _read_source(source)
    import anthropic

    client = anthropic.Anthropic(api_key=key)
    resp = client.messages.create(
        model="claude-sonnet-5-5",
        max_tokens=READER_MAX_TOKENS,
        messages=[{
            "role": "user",
            "content": [
                {"type": "image",
                 "source": {"type": "base64", "media_type": media_type,
                            "data": base64.b64encode(data).decode("ascii")}},
                {"type": "text", "text": PROMPT + hint},
            ],
        }],
    )
    return _parse_reply(reply_text(resp))

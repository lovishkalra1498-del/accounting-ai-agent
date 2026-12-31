# Receipt reader (v1.9 step 1): reads ONE receipt - a photo (PNG/JPG)
# or a PDF - with Claude vision and returns its key fields as a
# one-row DataFrame: vendor, date (YYYY-MM-DD), total, tax (0.0 when
# no tax is shown), description (a few words saying what was bought,
# doubling as a category guess) and confidence ("sure" / "unsure" -
# Claude marks the receipt "unsure" when any digit or letter was
# blurry or had to be guessed, so the accountant checks those fields
# first). Same approach as photo_import.py for statement photos:
# same _api_key() lookup, same model, same CSV-reply parsing.
#
# The receipt is only READ here. Nothing is matched, posted or
# saved: the app shows the extracted row in a review table so the
# accountant checks and corrects every field against the paper
# before it is used. AI drafts, the accountant decides.
#
# extract_receipt(source) returns (frame, error) - the tuple style
# voice.py uses: (one-row DataFrame, "") on success, or (empty
# DataFrame with the standard columns, "reason") when anything goes
# wrong, so the app can show the reason instead of crashing.
import base64
import io
import os

import pandas as pd
from dotenv import load_dotenv

from src.ai_reply import READER_MAX_TOKENS, reply_text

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


COLUMNS = ["vendor", "date", "total", "tax", "description", "confidence"]

PROMPT = """Read this receipt and extract its key fields.

Reply with ONLY CSV text - no explanation, no markdown fences.
The first line must be exactly:
vendor,date,total,tax,description,confidence
Then exactly ONE line for the receipt:
- vendor: the store or company name exactly as printed,
  with no commas inside it
- date as YYYY-MM-DD
- total: the final amount paid as a plain number,
  no commas, no currency symbols, no thousands separators
- tax: the tax amount printed on the receipt as a plain number,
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
    """Accept bytes, a path, or an uploaded file; return (bytes, media_type).

    The media type is sniffed from the file's actual bytes first:
    a phone or WhatsApp photo is often JPEG data under a .png
    name, and the API rejects the file when the declared type
    does not match the bytes. The reported mime and the file
    extension are only fallbacks for formats with no signature.
    """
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
        raise ValueError("Could not read the uploaded receipt.")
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
    if mime in _MEDIA_TYPES.values():
        return data, mime
    ext = os.path.splitext(name)[1].lower()
    if ext in _MEDIA_TYPES:
        return data, _MEDIA_TYPES[ext]
    raise ValueError("That file is not a receipt I can read - "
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


def _parse_reply(text):
    """Turn Claude's CSV reply into the one-row receipt DataFrame."""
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
        raise ValueError("I could not find the receipt details in that file. "
                         "Please try a clearer, straight-on photo of the receipt.")
    csv_text = "\n".join(text.splitlines()[start:])
    df = pd.read_csv(io.StringIO(csv_text), dtype=str,
                     keep_default_na=False)
    df.columns = [str(c).strip().lower() for c in df.columns]
    if not {"vendor", "date", "total"}.issubset(df.columns):
        raise ValueError("I could not read the receipt cleanly from that file. "
                         "Please try a clearer, straight-on photo of the receipt.")
    df = df.head(1).copy()
    for col in COLUMNS:
        if col not in df.columns:
            df[col] = "" if col != "tax" else 0
    df = df[COLUMNS]
    row = df.iloc[0]
    total = _money(row["total"])
    if total is None:
        raise ValueError("I could not read the total on that receipt. "
                         "Please try a clearer, straight-on photo of the receipt.")
    tax = _money(row["tax"])
    date = pd.to_datetime(str(row["date"]).strip(), errors="coerce")
    if pd.isna(date):
        raise ValueError("I could not read the date on that receipt. "
                         "Please try a clearer, straight-on photo of the receipt.")
    confidence = str(row["confidence"]).strip().lower()
    df["vendor"] = str(row["vendor"]).strip()
    df["date"] = date.strftime("%Y-%m-%d")
    df["total"] = total
    df["tax"] = tax if tax is not None else 0.0
    df["description"] = str(row["description"]).strip()
    df["confidence"] = "unsure" if confidence == "unsure" else "sure"
    return df.reset_index(drop=True)


def _ask_claude(data, media_type):
    """Send the receipt to Claude vision; return its CSV reply text."""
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
        max_tokens=READER_MAX_TOKENS,
        messages=[{
            "role": "user",
            "content": [block, {"type": "text", "text": PROMPT}],
        }],
    )
    return reply_text(resp)


def extract_receipt(source):
    """Read one receipt photo or PDF; return (frame, error).

    On success: (one-row DataFrame with COLUMNS, "").
    On any problem: (empty DataFrame with COLUMNS, "reason").
    """
    empty = pd.DataFrame(columns=COLUMNS)
    if not _api_key():
        return empty, ("Receipt reading needs the Anthropic API key, "
                       "and none was found.")
    try:
        data, media_type = _read_source(source)
        text = _ask_claude(data, media_type)
        return _parse_reply(text), ""
    except ValueError as exc:
        return empty, str(exc)
    except Exception as exc:
        return empty, str(exc)

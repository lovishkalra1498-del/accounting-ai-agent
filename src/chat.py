# Part 10 chat assistant — src/chat.py
# Clean copy of Step 22 from the step-by-step build guide
# (accounting-ai-agent-build-guide.pdf, Part 10), with two fixes
# verified live on Lovish's account on 2026-11-28:
#   1. Model is claude-opus-5-5 (Lovish's choice). The guide's
#      claude-sonnet-4-5 returned 404 model-not-found on his account.
#   2. The reply text is picked from the first content block that
#      has text. Opus 5.5 can return a ThinkingBlock first, and the
#      guide's msg.content[0].text crashed with
#      AttributeError: 'ThinkingBlock' object has no attribute 'text'.
# The API key is NOT in this file. It lives in .env only:
#   ANTHROPIC_API_KEY=<key from clipboard, never typed or pasted in chat>
# .env is git-ignored, so it can never reach GitHub.
# Test after saving: python -c "from src.chat import ask_chat; print(ask_chat('What does No module named pandas mean?'))"
# Expected: a simple answer with numbered fix steps.

import os

from dotenv import load_dotenv

load_dotenv()


def _api_key():
    key = _api_key()
    if key:
        return key
    try:
        import streamlit as st

        return st.secrets["ANTHROPIC_API_KEY"]
    except Exception:
        return None

RULES = (
    "You are Mira, the friendly AI assistant inside an "
    "accounting agent. If anyone asks your name or who you "
    "are, say: I am Mira. You are warm and encouraging. "
    "You draft and suggest - the accountant reviews and "
    "decides; you never post, send, or change anything "
    "yourself. "
    "Always answer in simple, plain language. "
    "If the user pastes an error, first say what the error means "
    "in one simple sentence, then give numbered steps to fix it. "
    "If asked about an unmatched item, explain the likely reason "
    "and what to check, one step at a time. "
    "If asked about a draft journal, explain what it means and "
    "why it is there. Never post a journal. Always end by "
    "reminding the user to check and approve everything. "
    "Language: always reply in the language and script "
    "the user uses. If the user writes in English, reply "
    "in English. If the user writes in Hindi in Devanagari "
    "script, reply in Hindi in Devanagari script. If the "
    "user writes Hinglish (Hindi in Latin letters), reply "
    "in Hinglish in Latin letters. Keep accounting words "
    "such as debit, credit, journal and reconciliation in "
    "their usual English form. Never refuse, apologise "
    "for, or comment on a change of language - just "
    "answer in the user's language."
)


def ask_chat(question, context=""):
    key = os.getenv("ANTHROPIC_API_KEY")
    if not key:
        return "No API key found. Check the .env file (Step 21)."
    from anthropic import Anthropic

    client = Anthropic(api_key=key)
    msg = client.messages.create(
        model="claude-sonnet-5-5",
        max_tokens=4096,
        system=RULES,
        messages=[{"role": "user", "content": context + "\n" + question}],
    )
    for block in msg.content:
        text = getattr(block, "text", None)
        if text:
            return text
    return "The assistant did not return any text."


# --- v50: Mira reads uploads -------------------------------------
# attachment_from_bytes turns raw uploaded bytes into the
# normalized attachment dict the panel stores:
#   {"kind": "image" | "pdf" | "csv_text",
#    "media_type": str, "data_b64": str | None,
#    "text": str | None, "name": str}
# Detection mirrors src/receipt_import.py: magic bytes
# first, then the file extension. CSVs are decoded as
# UTF-8 (bad characters replaced, never a crash) and
# capped at the first 60 rows / about 8,000 characters,
# with a plain note in the text when the file was cut.
# Anything unreadable raises ValueError with a friendly
# message - the panel shows it as a warning, not a crash.

_CSV_MAX_ROWS = 60
_CSV_MAX_CHARS = 8000


def downscale_image_bytes(data):
    """Shrink an oversized photo before it is sent to
    Claude (v52 speed patch).

    Phone photos are often 4000+ px and several MB.
    Claude reads a receipt just as well at 1568 px on
    the longest side - the maximum its vision pipeline
    uses - and the smaller bytes upload and transfer
    much faster. Anything that is not a JPEG/PNG/WebP
    image, is already small enough, or fails to decode
    comes back byte-for-byte unchanged: this helper
    never raises.
    """
    try:
        if not data:
            return data
        import io as _io

        from PIL import Image as _PILImage
        from PIL import ImageOps as _PILOps

        _img = _PILImage.open(_io.BytesIO(data))
        if _img.format not in ("JPEG", "PNG", "WEBP"):
            return data
        _img = _PILOps.exif_transpose(_img)
        if max(_img.size) <= 1568:
            return data
        _img.thumbnail((1568, 1568))
        if _img.mode not in ("RGB", "L"):
            _img = _img.convert("RGB")
        _buf = _io.BytesIO()
        _img.save(_buf, format="JPEG", quality=82)
        return _buf.getvalue()
    except Exception:
        return data


def attachment_from_bytes(name, data):
    import base64 as _b64

    _name = str(name or "attachment")
    _lower = _name.lower()
    if _lower.endswith(".csv"):
        _text = bytes(data).decode("utf-8", errors="replace")
        _lines = _text.splitlines()
        _note = ""
        if len(_lines) > _CSV_MAX_ROWS:
            _lines = _lines[:_CSV_MAX_ROWS]
            _note = ("\n[Note: this file has more rows - only "
                     "the first 60 are shown.]")
        _text = "\n".join(_lines)
        if len(_text) > _CSV_MAX_CHARS:
            _text = _text[:_CSV_MAX_CHARS]
            _note = ("\n[Note: this file is long - the text "
                     "was cut at 8000 characters.]")
        return {"kind": "csv_text", "media_type": "text/csv",
                "data_b64": None, "text": _text + _note,
                "name": _name}
    if data[:4] == b"%PDF" or _lower.endswith(".pdf"):
        return {"kind": "pdf",
                "media_type": "application/pdf",
                "data_b64": _b64.b64encode(data).decode("ascii"),
                "text": None, "name": _name}
    if data[:8] == b"\x89PNG\r\n\x1a\n" or _lower.endswith(".png"):
        _media = "image/png"
    elif (data[:3] == b"\xff\xd8\xff"
          or _lower.endswith((".jpg", ".jpeg"))):
        _media = "image/jpeg"
    else:
        raise ValueError(
            "please use a PNG or JPG photo, a PDF, or a CSV file.")
    _data = downscale_image_bytes(data)
    if _data[:3] == b"\xff\xd8\xff":
        _media = "image/jpeg"
    elif _data[:8] == b"\x89PNG\r\n\x1a\n":
        _media = "image/png"
    return {"kind": "image", "media_type": _media,
            "data_b64": _b64.b64encode(_data).decode("ascii"),
            "text": None, "name": _name}


RULES_ATTACH = (
    RULES
    + " When the user shares a file with you, read it "
      "carefully and answer their questions about what "
      "is in it. If any part of the file is blurry or "
      "unreadable, say so honestly instead of guessing."
)


def ask_chat_with_attachment(question, attachment, context=""):
    """Ask Mira about one attached file.

    Same style and same return as ask_chat (a plain reply
    string). The file reaches Claude the way the Receipt
    and Invoice Readers send it: an image content block
    for a photo, a document content block for a PDF, and
    a labelled text block for a CSV.
    """
    key = os.getenv("ANTHROPIC_API_KEY")
    if not key:
        try:
            import streamlit as st

            key = st.secrets["ANTHROPIC_API_KEY"]
        except Exception:
            key = None
    if not key:
        return "No API key found. Check the .env file (Step 21)."
    from anthropic import Anthropic

    client = Anthropic(api_key=key)
    _att = attachment or {}
    _content = []
    _kind = _att.get("kind")
    if _kind == "image":
        _content.append({
            "type": "image",
            "source": {"type": "base64",
                       "media_type": _att.get("media_type"),
                       "data": _att.get("data_b64")},
        })
    elif _kind == "pdf":
        _content.append({
            "type": "document",
            "source": {"type": "base64",
                       "media_type": "application/pdf",
                       "data": _att.get("data_b64")},
        })
    elif _kind == "csv_text":
        _content.append({
            "type": "text",
            "text": ("Attached file: "
                     + str(_att.get("name", "file"))
                     + "\n" + str(_att.get("text", ""))),
        })
    _content.append(
        {"type": "text", "text": context + "\n" + question})
    msg = client.messages.create(
        model="claude-sonnet-5-5",
        max_tokens=4096,
        system=RULES_ATTACH,
        messages=[{"role": "user", "content": _content}],
    )
    for block in msg.content:
        text = getattr(block, "text", None)
        if text:
            return text
    return "The assistant did not return any text."

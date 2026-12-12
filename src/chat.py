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


# --- v72: Mira gets hands - the tool-use loop (MCP Stage 1) ------
# ask_chat_with_tools is the panel's ask with the app's
# engines offered as tools (src/tools.py). Same model
# (claude-sonnet-5-5), same max_tokens (4096), same first
# message the two asks above send today - context plus
# the question, with the attachment blocks first when a file is
# attached - and the panel passes the same v68 history text
# as the context. Plain conversation makes exactly one API
# call, uses no tool, and returns the first text block,
# exactly as ask_chat does. When the model calls tools, each
# call runs through src.tools.dispatch_tool - which enforces
# the permission fences and writes the audit log - and the
# tool's workpaper comes back as a tool_result. At most
# MAX_TOOL_CALLS tool calls per order; past the cap the model
# must summarise honestly what was done and what remains.

RULES_TOOLS = (
    " You also have tools now - the app's own engines, "
    "listed in the tool definitions. Use a tool when the "
    "user asks you to DO something a tool does: reconcile "
    "the bank or the card, read an attached invoice or "
    "receipt with the app's reader, check for duplicates, "
    "send a result to the Reviewer, or project the cash "
    "flow. For plain questions and conversation, answer "
    "directly without tools, exactly as before. Chain "
    "tools when the order needs it - for example, run the "
    "reconciliation first, then send its result to "
    "review_this. Every tool call needs a one-sentence "
    "reason: it goes into the audit log the accountant can "
    "download. "
    "Write your final answer like a workpaper summary: "
    "the findings first, then the evidence behind them "
    "(the amounts, dates and lines the tool returned), "
    "then what needs the accountant's decision. Always "
    "say WHICH tool produced each finding - never present "
    "a tool's result as your own guess, and never invent "
    "a number no tool returned. If a tool refuses - the "
    "data is not in this session, or the action is "
    "outside your fences - say so plainly, say what is "
    "missing or why, and do not pretend the work was "
    "done. You have at most 8 tool calls for one order; "
    "if you run out, summarise honestly what was "
    "completed and what remains. You cannot post, pay, "
    "send, file, delete or close anything, and no tool "
    "can either - if the user asks for that, explain "
    "that you draft and check, and the accountant "
    "decides and does."
)

MAX_TOOL_CALLS = 8
_MAX_TOOL_ROUNDS = 12


def _first_text(msg):
    for block in msg.content:
        text = getattr(block, "text", None)
        if text:
            return text
    return None


def ask_chat_with_tools(question, context="", session=None,
                        attachment=None, _client=None):
    """Ask Mira, with the app's tools in her hands.

    question / context / attachment: the same contract
    as ask_chat and ask_chat_with_attachment. session:
    the app session mapping the tools may read (and the
    one place the audit log is written); None means the
    tools see an empty session and every data tool will
    refuse honestly. _client: an Anthropic-shaped client
    for tests; the real client is built exactly the way
    ask_chat_with_attachment builds it.
    """
    if _client is None:
        key = os.getenv("ANTHROPIC_API_KEY")
        if not key:
            try:
                import streamlit as st

                key = st.secrets["ANTHROPIC_API_KEY"]
            except Exception:
                key = None
        if not key:
            return ("No API key found. Check the .env file "
                    "(Step 21).")
        from anthropic import Anthropic

        client = Anthropic(api_key=key)
    else:
        client = _client

    from src.tools import TOOL_DEFS, ToolContext, dispatch_tool

    _att = attachment or None
    if _att:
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
        _first = _content
        _system = RULES_ATTACH + RULES_TOOLS
    else:
        _first = context + "\n" + question
        _system = RULES + RULES_TOOLS
    _ctx = ToolContext(session=session, attachment=_att,
                       user_order=question)
    _messages = [{"role": "user", "content": _first}]
    _calls = 0
    for _round in range(_MAX_TOOL_ROUNDS):
        _kwargs = {"model": "claude-sonnet-5-5",
                   "max_tokens": 4096,
                   "system": _system,
                   "messages": _messages}
        if _calls < MAX_TOOL_CALLS:
            _kwargs["tools"] = TOOL_DEFS
        _msg = client.messages.create(**_kwargs)
        _uses = [b for b in _msg.content
                 if getattr(b, "type", None) == "tool_use"]
        if not _uses:
            return (_first_text(_msg)
                    or "The assistant did not return any text.")
        _messages.append(
            {"role": "assistant", "content": list(_msg.content)})
        _results = []
        for _block in _uses:
            if _calls >= MAX_TOOL_CALLS:
                _results.append({
                    "type": "tool_result",
                    "tool_use_id": _block.id,
                    "content": (
                        "The tool-call limit for this order "
                        "(8) has been reached - this call "
                        "was NOT run and NOT logged as a "
                        "call. Summarise now: what was "
                        "completed, what the tools found, "
                        "and what remains for the "
                        "accountant."),
                    "is_error": True})
                continue
            _outcome = dispatch_tool(
                _block.name, dict(_block.input or {}), _ctx)
            _calls += 1
            _results.append({
                "type": "tool_result",
                "tool_use_id": _block.id,
                "content": _outcome["text"],
                "is_error": _outcome["status"] != "ok"})
        _messages.append({"role": "user", "content": _results})
    return ("I started that order but it kept branching "
            "and I could not finish it cleanly. Nothing "
            "was changed. Ask me for one piece at a "
            "time and I will do each piece with the "
            "tools.")


# --- v73: MCP Stage 2 - one sentence for the new tool ------------
# Append-only, exactly as v72 appended to the pre-v72
# file: every byte above is the v72 file untouched.
# RULES_TOOLS gains ONE sentence naming the QuickBooks
# tool and its source, so Mira offers
# get_chart_of_accounts deliberately and names the
# QuickBooks MCP server as the chart's source.
# ask_chat_with_tools reads RULES_TOOLS from the
# module globals when it runs, so the rebinding
# below is the whole change; RULES and RULES_ATTACH
# are not touched, and plain conversation is
# otherwise byte-for-byte the v72 behaviour.

RULES_TOOLS = RULES_TOOLS + (
    " You also have get_chart_of_accounts: when "
    "the user asks for the chart of accounts, "
    "call it - it reads the live chart from the "
    "connected QuickBooks sandbox company "
    "through the QuickBooks MCP server, and you "
    "must name that server as the source of the "
    "chart in your answer.")

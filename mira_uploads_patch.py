"""mira_uploads_patch.py - v50: Mira reads uploads.

Why: until now, Mira could only talk about what the user
typed or said. If a user had a receipt photo, a PDF bill or
a CSV export, they had to leave the chat, find the right
tool page and upload it there. Lovish wants the ChatGPT-
style flow inside Mira's own panel: tap the + , attach a
photo / PDF / CSV - or shoot a photo with the camera,
including on a phone - and ask Mira about it right there.

What changes:

src/chat.py (the original ask_chat is NOT touched):
- attachment_from_bytes(name, data): turns raw uploaded
  bytes into the normalized attachment dict the panel
  stores: {"kind", "media_type", "data_b64", "text",
  "name"}. Detection mirrors src/receipt_import.py
  (magic bytes first, then the file extension): PDF ->
  kind "pdf"; PNG/JPG -> kind "image" with the right
  media_type; CSV -> kind "csv_text", decoded as UTF-8
  (errors replaced, never a crash), capped at the first
  60 rows and about 8,000 characters, with a plain note
  in the text when the file was cut. Anything else
  raises ValueError with a friendly message.
- ask_chat_with_attachment(question, attachment,
  context=""): same calling style and same return as
  ask_chat (a plain reply string), same model
  (claude-opus-5-5), same key lookup (environment first,
  then Streamlit Secrets - the key itself is never in
  this file). The file goes to Claude the same way the
  Receipt/Invoice Readers send it: an image content
  block for photos, a document content block for PDFs,
  and for CSV a labelled text block with the file name.
  The system prompt is Mira's RULES plus one line: when
  the user shares a file, read it carefully, and if any
  part is blurry or unreadable, say so honestly instead
  of guessing.

src/app.py (four anchored changes, panel only):
1. Imports: ask_chat_with_attachment as
   _panel_ask_attach and attachment_from_bytes as
   _panel_make_attachment, next to the existing
   _panel_ask import.
2. Attach UI: above the chat messages, an expander
   "➕ Attach a photo, PDF or CSV" (collapsed by
   default) holding an st.file_uploader (png, jpg,
   jpeg, pdf, csv; key "mira_file") and an
   st.camera_input ("📷 Or take a photo"; key
   "mira_cam"). Whichever of the two changed most
   recently wins (tracked by a content signature per
   widget). The normalized attachment is stored in
   session_state["mira_attachment"]; a caption line
   "📎 Attached: <name> - ask me about it" and a small
   "✖ Remove" button appear while one is attached.
   A file Mira cannot read shows a friendly st.warning
   in the panel - never a crash. The attachment STAYS
   attached after sending, so follow-up questions about
   the same receipt keep working, until the user
   removes it or attaches a different one.
3. Typed Send handler: with an attachment present, the
   reply comes from _panel_ask_attach; without one,
   the original _panel_ask path is unchanged. An EMPTY
   message sent with an attachment uses the default
   question "Please read the attached file and tell me
   what it is and the key details I should know." The
   user bubble shows "📎 <name> - <question>". Replies
   flow through the same panel_msgs append + mira_say
   mechanism, so v46 spoken replies keep working.
4. Voice handler: a spoken question is also answered
   with the attachment when one is attached (same
   _panel_ask_attach call); otherwise unchanged.

Nothing else changes: the readers, the call flow, the
profile header and every other page stay as they are.
Mira still only reads and answers - she never posts,
sends or changes anything.

Run from the project root:
    PYTHONPATH=. .venv/bin/python mira_uploads_patch.py
Aborts, changing nothing, if any anchor is not found
exactly once or the patch is already applied.
"""
import sys

APP_PATH = "src/app.py"
CHAT_PATH = "src/chat.py"

# ------------------------------------------------------------------
# chat.py: append the attachment helpers after ask_chat.
# Anchor: the final line of ask_chat (and of the file).
# ------------------------------------------------------------------
CHAT_OLD = '''    return "The assistant did not return any text."
'''

CHAT_NEW = '''    return "The assistant did not return any text."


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
            _note = ("\\n[Note: this file has more rows - only "
                     "the first 60 are shown.]")
        _text = "\\n".join(_lines)
        if len(_text) > _CSV_MAX_CHARS:
            _text = _text[:_CSV_MAX_CHARS]
            _note = ("\\n[Note: this file is long - the text "
                     "was cut at 8000 characters.]")
        return {"kind": "csv_text", "media_type": "text/csv",
                "data_b64": None, "text": _text + _note,
                "name": _name}
    if data[:4] == b"%PDF" or _lower.endswith(".pdf"):
        return {"kind": "pdf",
                "media_type": "application/pdf",
                "data_b64": _b64.b64encode(data).decode("ascii"),
                "text": None, "name": _name}
    if data[:8] == b"\\x89PNG\\r\\n\\x1a\\n" or _lower.endswith(".png"):
        _media = "image/png"
    elif (data[:3] == b"\\xff\\xd8\\xff"
          or _lower.endswith((".jpg", ".jpeg"))):
        _media = "image/jpeg"
    else:
        raise ValueError(
            "please use a PNG or JPG photo, a PDF, or a CSV file.")
    return {"kind": "image", "media_type": _media,
            "data_b64": _b64.b64encode(data).decode("ascii"),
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
                     + "\\n" + str(_att.get("text", ""))),
        })
    _content.append(
        {"type": "text", "text": context + "\\n" + question})
    msg = client.messages.create(
        model="claude-opus-5-5",
        max_tokens=1000,
        system=RULES_ATTACH,
        messages=[{"role": "user", "content": _content}],
    )
    for block in msg.content:
        text = getattr(block, "text", None)
        if text:
            return text
    return "The assistant did not return any text."
'''

# ------------------------------------------------------------------
# app.py anchor 1: panel imports.
# ------------------------------------------------------------------
APP1_OLD = '''from src.chat import ask_chat as _panel_ask
'''
APP1_NEW = '''from src.chat import ask_chat as _panel_ask
from src.chat import ask_chat_with_attachment as _panel_ask_attach
from src.chat import attachment_from_bytes as _panel_make_attachment
'''

# ------------------------------------------------------------------
# app.py anchor 2: the attach UI, inserted directly above
# the greeting / messages block (which is above the input).
# ------------------------------------------------------------------
APP2_OLD = '''        if not st.session_state["panel_msgs"]:
'''
APP2_NEW = '''        # --- v50: attach a photo, PDF or CSV for Mira ---
        # The expander holds a file uploader and a camera
        # input (on a phone the camera opens the real
        # camera). Whichever changed most recently wins,
        # tracked by a content signature per widget. The
        # normalized attachment stays in
        # session_state["mira_attachment"] until the user
        # removes it, so follow-up questions about the
        # same file keep working.
        with st.expander("\\u2795 Attach a photo, PDF or CSV"):
            _mira_up = st.file_uploader(
                "Attach a photo, PDF or CSV",
                type=["png", "jpg", "jpeg", "pdf", "csv"],
                key="mira_file", label_visibility="collapsed")
            _mira_cam = st.camera_input(
                "\\U0001F4F7 Or take a photo", key="mira_cam")
        for _att_src, _att_up in (("file", _mira_up),
                                  ("cam", _mira_cam)):
            if _att_up is not None:
                try:
                    _att_raw = _att_up.getvalue()
                except Exception:
                    _att_raw = None
                if _att_raw:
                    import hashlib as _att_hl
                    _att_sig = _att_hl.md5(_att_raw).hexdigest()
                    _att_seen = "mira_att_seen_" + _att_src
                    if (st.session_state.get(_att_seen)
                            != _att_sig):
                        st.session_state[_att_seen] = _att_sig
                        try:
                            st.session_state[
                                "mira_attachment"] = (
                                _panel_make_attachment(
                                    getattr(_att_up, "name", "")
                                    or "attachment",
                                    _att_raw))
                        except Exception as _att_err:
                            st.warning(
                                "\\U0001F4CE I could not read "
                                "that file: " + str(_att_err))
        _mira_att = st.session_state.get("mira_attachment")
        if _mira_att:
            _att_cap_l, _att_cap_r = st.columns([5, 1])
            with _att_cap_l:
                st.caption("\\U0001F4CE Attached: "
                           + str(_mira_att.get("name", "file"))
                           + " - ask me about it")
            with _att_cap_r:
                if st.button("\\u2716 Remove",
                             key="mira_att_remove"):
                    st.session_state["mira_attachment"] = None
                    st.rerun()
        if not st.session_state["panel_msgs"]:
'''

# ------------------------------------------------------------------
# app.py anchor 3: the typed Send handler.
# ------------------------------------------------------------------
APP3_OLD = '''        if _sent and _typed and _typed.strip():
            st.session_state["panel_msgs"].append(
                {"role": "user", "text": _typed.strip()})
            with st.spinner("Thinking..."):
                _reply = _panel_ask(_typed.strip())
'''
APP3_NEW = '''        _mira_att_now = st.session_state.get("mira_attachment")
        if _sent and ((_typed and _typed.strip())
                      or _mira_att_now):
            _question = (
                _typed.strip() if _typed and _typed.strip()
                else "Please read the attached file and tell "
                     "me what it is and the key details I "
                     "should know.")
            _shown = _question
            if _mira_att_now:
                _shown = ("\\U0001F4CE "
                          + str(_mira_att_now.get("name", "file"))
                          + " - " + _question)
            st.session_state["panel_msgs"].append(
                {"role": "user", "text": _shown})
            with st.spinner("Thinking..."):
                if _mira_att_now:
                    _reply = _panel_ask_attach(
                        _question, _mira_att_now)
                else:
                    _reply = _panel_ask(_question)
'''

# ------------------------------------------------------------------
# app.py anchor 4: the voice handler also uses the attachment.
# ------------------------------------------------------------------
APP4_OLD = '''                        _voice_reply = _panel_ask(_heard)
'''
APP4_NEW = '''                        if st.session_state.get(
                                "mira_attachment"):
                            _voice_reply = _panel_ask_attach(
                                _heard,
                                st.session_state[
                                    "mira_attachment"])
                        else:
                            _voice_reply = _panel_ask(_heard)
'''


def _size(text):
    return len(text.encode("utf-8"))


def main():
    with open(APP_PATH, "r", encoding="utf-8") as f:
        app = f.read()
    with open(CHAT_PATH, "r", encoding="utf-8") as f:
        chat = f.read()
    app_before = _size(app)
    chat_before = _size(chat)

    if "ask_chat_with_attachment" in chat:
        print("ABORT - chat.py already has the v50 "
              "attachment functions")
        return 1
    if "mira_attachment" in app:
        print("ABORT - app.py already has the v50 "
              "attach UI")
        return 1
    for label, text, anchor in (
            ("chat.py ask_chat tail", chat, CHAT_OLD),
            ("app.py panel imports", app, APP1_OLD),
            ("app.py greeting block", app, APP2_OLD),
            ("app.py typed Send handler", app, APP3_OLD),
            ("app.py voice handler", app, APP4_OLD)):
        if text.count(anchor) != 1:
            print("ABORT - " + label + " anchor found "
                  + str(text.count(anchor))
                  + " times (need 1)")
            return 1

    chat = chat.replace(CHAT_OLD, CHAT_NEW, 1)
    app = app.replace(APP1_OLD, APP1_NEW, 1)
    app = app.replace(APP2_OLD, APP2_NEW, 1)
    app = app.replace(APP3_OLD, APP3_NEW, 1)
    app = app.replace(APP4_OLD, APP4_NEW, 1)

    with open(CHAT_PATH, "w", encoding="utf-8") as f:
        f.write(chat)
    with open(APP_PATH, "w", encoding="utf-8") as f:
        f.write(app)
    print("PATCHED OK - chat.py %d -> %d bytes; "
          "app.py %d -> %d bytes"
          % (chat_before, _size(chat),
             app_before, _size(app)))
    return 0


if __name__ == "__main__":
    sys.exit(main())

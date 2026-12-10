"""mira_call_context_patch.py - v50.2: Call Mira knows
your upload.

Why: v50 taught panel-Mira to read uploads (a photo, a
PDF, a CSV), but the real-time "Call Mira" voice
conversation (v47/v48, Deepgram Voice Agent) is a
separate conversation with its own think prompt - it
never sees the panel's session state. So Lovish could
attach a receipt, tap Call Mira, ask "explain what I
sent you", and call-Mira would honestly answer that she
cannot view attachments. The file was in the chat; the
call simply had no door to it.

What changes (src/app.py only, two anchored edits;
chat.py and voice.py are not touched):

1. A module-level helper, _mira_call_settings(), sits
   right after the _MIRA_CALL_SETTINGS dict. It returns
   the Settings dict for the call payload:
   - No attachment in session state: it returns
     _MIRA_CALL_SETTINGS itself, so the generated
     payload is byte-identical to v47/v48.
   - Attachment present: it returns a deep copy whose
     think prompt gains a clearly delimited
     "--- ATTACHED FILE ---" note:
       * CSV / text: the file's text itself, truncated
         to 6,000 characters with a "[truncated]"
         marker when cut.
       * Photo / PDF: a one-time spoken-briefing
         description produced by the panel brain
         (_panel_ask_attach) with a fixed instruction
         to read out all visible text, names, dates,
         numbers and totals exactly. The description is
         cached in session state
         (mira_call_att_sig / mira_call_att_note),
         keyed by an MD5 signature of the attachment's
         kind + name + content, so re-renders and
         repeat calls with the same file never re-bill;
         a new attachment makes a fresh description.
     The whole injected note is capped at 8,000
     characters.
   - Any failure while building the note (API error,
     missing key, unexpected attachment shape) falls
     back to the plain settings: a call must never
     break because of this feature, and no raw error is
     shown in the call card.

2. The call-card payload assembly now dumps
   _mira_call_settings() instead of the bare
   _MIRA_CALL_SETTINGS dict.

Behaviour preserved exactly: token minting and caching,
local call mode, captions, barge-in, End call, the v46
spoken replies, the v50 panel reading, and the base
_MIRA_CALL_SETTINGS dict itself (the helper never
mutates it - it deep-copies before appending).

Honest limit: the note is a snapshot taken when the
call starts - attach first, then call. A file attached
mid-call is not seen until the next call, and very
large files are truncated as described above.

Run from the project root:
    .venv/bin/python mira_call_context_patch.py
Aborts, changing nothing, if either anchor is not found
exactly once or the patch is already applied.
"""
import sys

APP_PATH = "src/app.py"

OLD1 = r'''        "greeting": "Hi! I'm Mira, your AI assistant. Ask me anything about your books.",
    },
}
_MIRA_CALL_HTML = """<style>'''

NEW1 = r'''        "greeting": "Hi! I'm Mira, your AI assistant. Ask me anything about your books.",
    },
}


def _mira_call_settings():
    """Settings dict for the Call Mira payload (v50.2).

    The live voice agent is a separate conversation and
    cannot see panel uploads on its own, so when the
    user attached a file before the call, the think
    prompt gains an "ATTACHED FILE" note with the
    file's content: CSV text directly (truncated), or
    a one-time spoken-briefing description for a photo
    or PDF, cached in session state by the attachment's
    content signature so repeat calls do not re-bill.
    With no attachment - or if anything goes wrong
    while building the note - the original settings are
    returned untouched: a call must never break over
    this feature.
    """
    try:
        _att = st.session_state.get("mira_attachment")
        if not _att:
            return _MIRA_CALL_SETTINGS
        import copy as _copy
        import hashlib as _hl

        _kind = str(_att.get("kind", ""))
        _name = str(_att.get("name", "file"))
        _sig = _hl.md5((
            _kind + "|" + _name + "|"
            + str(_att.get("data_b64")
                  or _att.get("text") or "")
        ).encode("utf-8", "replace")).hexdigest()
        _content = None
        if _kind == "csv_text":
            _content = str(_att.get("text") or "")
            if len(_content) > 6000:
                _content = (_content[:6000]
                            + "\n[truncated]")
        elif _kind in ("image", "pdf"):
            if (st.session_state.get(
                    "mira_call_att_sig") == _sig
                    and st.session_state.get(
                        "mira_call_att_note")):
                _content = st.session_state[
                    "mira_call_att_note"]
            else:
                _desc = _panel_ask_attach(
                    "Describe this file in detail for a "
                    "voice briefing: read out all visible "
                    "text, names, dates, numbers and "
                    "totals exactly.", _att)
                if (not _desc
                        or str(_desc).startswith(
                            "No API key found")):
                    return _MIRA_CALL_SETTINGS
                _content = str(_desc)
                st.session_state["mira_call_att_sig"] = (
                    _sig)
                st.session_state["mira_call_att_note"] = (
                    _content)
        if not _content:
            return _MIRA_CALL_SETTINGS
        _note = (
            "\n\n--- ATTACHED FILE ---\n"
            "The user attached a file named \"" + _name
            + "\" in the chat panel before this call. "
            "Its content follows. When the user says "
            "'the photo I sent', 'the file I sent', or "
            "asks about what they uploaded, answer from "
            "this content. Do not say you cannot see "
            "attachments - for this call, the file's "
            "content is right here.\n"
            + _content)
        if len(_note) > 8000:
            _note = _note[:8000]
        _settings = _copy.deepcopy(_MIRA_CALL_SETTINGS)
        _settings["agent"]["think"]["prompt"] = (
            _MIRA_CALL_SETTINGS["agent"]["think"]["prompt"]
            + _note)
        return _settings
    except Exception:
        return _MIRA_CALL_SETTINGS


_MIRA_CALL_HTML = """<style>'''

OLD2 = r'''                _call_html = _MIRA_CALL_HTML.replace(
                    "__TOKEN__", _tok).replace(
                    "__SUBPROTO__",
                    "token" if _local_call else "bearer"
                    ).replace(
                    "__AVATAR__", _avatar64).replace(
                    "__SETTINGS__",
                    _json.dumps(_MIRA_CALL_SETTINGS))'''

NEW2 = r'''                _call_html = _MIRA_CALL_HTML.replace(
                    "__TOKEN__", _tok).replace(
                    "__SUBPROTO__",
                    "token" if _local_call else "bearer"
                    ).replace(
                    "__AVATAR__", _avatar64).replace(
                    "__SETTINGS__",
                    _json.dumps(_mira_call_settings()))'''


def _size(text):
    return len(text.encode("utf-8"))


def main():
    with open(APP_PATH, "r", encoding="utf-8") as f:
        app = f.read()
    before = _size(app)

    if "_mira_call_settings" in app:
        print("ABORT - app.py already has the v50.2 "
              "call-context patch")
        return 1
    if app.count(OLD1) != 1:
        print("ABORT - app.py settings anchor found " +
              str(app.count(OLD1)) + " times (need 1)")
        return 1
    if app.count(OLD2) != 1:
        print("ABORT - app.py payload anchor found " +
              str(app.count(OLD2)) + " times (need 1)")
        return 1

    app = app.replace(OLD1, NEW1, 1)
    app = app.replace(OLD2, NEW2, 1)

    with open(APP_PATH, "w", encoding="utf-8") as f:
        f.write(app)
    print("PATCHED OK - app.py %d -> %d bytes"
          % (before, _size(app)))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""mira_local_call_patch.py - v48: Call Mira local mode.

Why: v47's Call Mira mints a short-lived token via Deepgram's
/v1/auth/grant endpoint, but that endpoint only accepts a
Member-permission API key. A standard (Default-role) key gets
a 403 and the call never starts. On his OWN computer there is
a simpler path: the browser can open the Voice Agent
WebSocket with the raw API key itself - Deepgram uses the
WebSocket subprotocol "token" for raw keys ("bearer" is the
one for minted JWTs). This patch adds that as an opt-in
LOCAL mode; the public site keeps the secure v47 token flow.

Two files change:
1. src/voice.py gains raw_key(): returns the Deepgram API
   key itself, via the same _api_key() lookup transcribe,
   speak and call_token already share (environment / .env
   first, then Streamlit Secrets); None when no key is set.
2. src/app.py: a "Local call mode - this computer only"
   checkbox appears under the Call Mira button (session key
   "mira_local_call", default OFF), with a caption warning
   that local mode uses the key directly in this browser on
   this computer and must never be used on the public site.
   - Mode OFF: v47 behaviour is unchanged - a token is
     minted/cached and the component connects with
     ["bearer", token].
   - Mode ON: no token is minted. The raw key from
     raw_key() is handed to the same call card and the
     component connects with ["token", key]. If no key is
     configured, a friendly error shows in the panel instead
     of the call card (same style as the v47 error).

Every replacement is anchored on an exact string that must
appear exactly once; if any anchor is missing or duplicated
the script aborts and changes NOTHING.

Run from the project root:
  PYTHONPATH=. .venv/bin/python mira_local_call_patch.py
"""

import io
import os
import sys

# ---------------------------------------------------------------- voice.py
VOICE_ANCHOR = (
    '    if not token:\n'
    '        return None, "The voice service did not return a token."\n'
    '    return token, None\n'
)

VOICE_NEW = VOICE_ANCHOR + '''
# --- Call Mira local mode (v48): the raw key itself --------
# raw_key() returns the Deepgram API key itself, using the
# exact same lookup as transcribe/speak/call_token - it calls
# their shared _api_key() (the DEEPGRAM_API_KEY environment
# variable / .env first, then Streamlit Secrets). Returns
# None when no key is configured. It exists ONLY for the
# local call mode in app.py: on his own computer the browser
# connects to the Voice Agent with the raw key (WebSocket
# subprotocol "token") because a Default-role key cannot
# mint /v1/auth/grant tokens - that endpoint needs a Member
# key. NEVER use this on the public site: the v47 token
# flow above stays the default there.

def raw_key():
    return _api_key()
'''

# ------------------------------------------------------------------ app.py
IMPORT_OLD = 'from src.voice import call_token as _call_token'
IMPORT_NEW = (
    'from src.voice import call_token as _call_token\n'
    'from src.voice import raw_key as _raw_key'
)

WS_OLD = '      ws = new WebSocket(WS_URL, ["bearer", TOKEN]);'
WS_NEW = '      ws = new WebSocket(WS_URL, ["__SUBPROTO__", TOKEN]);'

CRED_OLD = (
    '        if st.session_state.get("mira_call"):\n'
    '            import time as _time\n'
    '            _tok = st.session_state.get("mira_call_token")\n'
    '            _tok_age = _time.time() - st.session_state.get(\n'
    '                "mira_call_token_at", 0)\n'
    '            if not _tok or _tok_age > 120:\n'
    '                _tok, _tok_err = _call_token()\n'
    '                if _tok_err or not _tok:\n'
    '                    st.session_state["mira_call"] = False\n'
    '                    st.error("\\U0001F4DE " + (\n'
    '                        _tok_err or\n'
    '                        "Could not start the call."))\n'
    '                    _tok = None\n'
    '                else:\n'
    '                    st.session_state["mira_call_token"] = (\n'
    '                        _tok)\n'
    '                    st.session_state["mira_call_token_at"] = (\n'
    '                        _time.time())\n'
    '            if _tok:\n'
)

CRED_NEW = (
    '        if st.session_state.get("mira_call"):\n'
    '            import time as _time\n'
    '            # v48: local call mode skips the token grant\n'
    '            # (a Default-role key cannot mint one) and\n'
    '            # connects with the raw key instead. Local\n'
    '            # mode OFF = the v47 token flow, unchanged.\n'
    '            _local_call = bool(st.session_state.get(\n'
    '                "mira_local_call"))\n'
    '            _tok = None\n'
    '            if _local_call:\n'
    '                _tok = _raw_key()\n'
    '                if not _tok:\n'
    '                    st.session_state["mira_call"] = False\n'
    '                    st.error("\\U0001F4DE No Deepgram API key "\n'
    '                             "found for local call mode. Add "\n'
    '                             "DEEPGRAM_API_KEY to the .env "\n'
    '                             "file on this computer, then tap "\n'
    '                             "Call Mira again.")\n'
    '            else:\n'
    '                _tok = st.session_state.get("mira_call_token")\n'
    '                _tok_age = _time.time() - st.session_state.get(\n'
    '                    "mira_call_token_at", 0)\n'
    '                if not _tok or _tok_age > 120:\n'
    '                    _tok, _tok_err = _call_token()\n'
    '                    if _tok_err or not _tok:\n'
    '                        st.session_state["mira_call"] = False\n'
    '                        st.error("\\U0001F4DE " + (\n'
    '                            _tok_err or\n'
    '                            "Could not start the call."))\n'
    '                        _tok = None\n'
    '                    else:\n'
    '                        st.session_state["mira_call_token"] = (\n'
    '                            _tok)\n'
    '                        st.session_state[\n'
    '                            "mira_call_token_at"] = (\n'
    '                            _time.time())\n'
    '            if _tok:\n'
)

RENDER_OLD = (
    '                _call_html = _MIRA_CALL_HTML.replace(\n'
    '                    "__TOKEN__", _tok).replace(\n'
    '                    "__AVATAR__", _avatar64).replace(\n'
    '                    "__SETTINGS__",\n'
    '                    _json.dumps(_MIRA_CALL_SETTINGS))\n'
)

RENDER_NEW = (
    '                _call_html = _MIRA_CALL_HTML.replace(\n'
    '                    "__TOKEN__", _tok).replace(\n'
    '                    "__SUBPROTO__",\n'
    '                    "token" if _local_call else "bearer"\n'
    '                    ).replace(\n'
    '                    "__AVATAR__", _avatar64).replace(\n'
    '                    "__SETTINGS__",\n'
    '                    _json.dumps(_MIRA_CALL_SETTINGS))\n'
)

CHECKBOX_OLD = (
    '        elif st.button("\\U0001F4DE Call Mira",\n'
    '                       key="mira_call_btn",\n'
    '                       help="Talk to Mira out loud, hands-free"):\n'
    '            st.session_state["mira_call"] = True\n'
    '            st.rerun()\n'
)

CHECKBOX_NEW = CHECKBOX_OLD + (
    '        st.checkbox("\\U0001F4BB Local call mode"\n'
    '                    " - this computer only",\n'
    '                    key="mira_local_call", value=False,\n'
    '                    help="Only for the app running on your "\n'
    '                         "own computer: the call connects "\n'
    '                         "with your Deepgram key directly, "\n'
    '                         "because a standard key cannot "\n'
    '                         "mint call tokens.")\n'
    '        if st.session_state.get("mira_local_call"):\n'
    '            st.caption("Local mode uses your API key "\n'
    '                       "directly in this browser, on this "\n'
    '                       "computer only. Do not use it on "\n'
    '                       "the public or shared site.")\n'
)

APP_PAIRS = [
    (IMPORT_OLD, IMPORT_NEW),
    (WS_OLD, WS_NEW),
    (CRED_OLD, CRED_NEW),
    (RENDER_OLD, RENDER_NEW),
    (CHECKBOX_OLD, CHECKBOX_NEW),
]


def _read(path):
    with io.open(path, encoding="utf-8") as fh:
        return fh.read()


def _write(path, text):
    with io.open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)


def _size(text):
    return len(text.encode("utf-8"))


def main():
    voice_path = os.path.join("src", "voice.py")
    app_path = os.path.join("src", "app.py")
    for path in (voice_path, app_path):
        if not os.path.exists(path):
            print("ABORT - cannot find " + path +
                  " (run from the project root)")
            return 1

    voice = _read(voice_path)
    app = _read(app_path)
    voice_before, app_before = _size(voice), _size(app)

    # --- check every anchor first; change nothing until all pass
    if voice.count(VOICE_ANCHOR) != 1:
        print("ABORT - voice.py anchor found " +
              str(voice.count(VOICE_ANCHOR)) + " times (need 1)")
        return 1
    if "def raw_key(" in voice:
        print("ABORT - voice.py already has raw_key()")
        return 1
    if "mira_local_call" in app:
        print("ABORT - app.py already has the v48 local mode")
        return 1
    for old, _new in APP_PAIRS:
        if app.count(old) != 1:
            print("ABORT - app.py anchor found " +
                  str(app.count(old)) + " times (need 1): " +
                  old.split("\n")[0][:70])
            return 1

    # --- apply
    voice = voice.replace(VOICE_ANCHOR, VOICE_NEW, 1)
    for old, new in APP_PAIRS:
        app = app.replace(old, new, 1)

    _write(voice_path, voice)
    _write(app_path, app)
    print("PATCHED OK - voice.py %d -> %d bytes; "
          "app.py %d -> %d bytes"
          % (voice_before, _size(voice), app_before, _size(app)))
    return 0


if __name__ == "__main__":
    sys.exit(main())

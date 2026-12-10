"""mira_voice_patch.py - v46: Mira speaks her replies.

Two files change:
1. src/voice.py gains a speak() function (Deepgram text-to-
   speech, Aura "asteria" - a warm, friendly American female
   voice) that uses the SAME _api_key() helper as transcribe,
   plus a _speech_text() cleaner that strips markdown/emoji
   and caps the spoken length.
2. src/app.py: the assistant panel imports speak; after every
   new Mira reply (typed or voice) the reply text is queued in
   session_state["mira_say"]; on the next run the panel calls
   speak() and plays the audio with autoplay (falling back to
   a visible player), while Mira's header avatar gets a soft
   mint pulse ring for about as long as she is speaking. A
   "Mira speaks her replies" toggle in the panel mutes her.

Every replacement is anchored on an exact string that must
appear exactly once; if any anchor is missing or duplicated
the script aborts and changes NOTHING.

Run from the project root:  .venv/bin/python mira_voice_patch.py
"""

import io
import os
import sys

# ---------------------------------------------------------------- voice.py
VOICE_ADD = '''

# --- Mira's voice (v46): text -> spoken audio ---------------
# speak(text) returns (audio_bytes, error) in the same style
# as transcribe: (b"mp3...", "") on success, (b"", "reason")
# when something went wrong. Uses the SAME Deepgram key as
# transcribe (see _api_key). The voice is Deepgram's Aura
# "asteria" - a warm, friendly American female voice.

import re as _re

_SPEAK_URL = "https://api.deepgram.com/v1/speak"
_SPEAK_PARAMS = {"model": "aura-asteria-en", "encoding": "mp3"}


def _speech_text(text):
    """Make a chat reply safe to say out loud: strip markdown
    and emoji, collapse whitespace, and cap the length at the
    last full sentence under ~700 characters, so a spoken
    reply stays short and costs almost nothing."""
    t = text or ""
    t = _re.sub(r"\\[([^\\]]*)\\]\\([^)]*\\)", r"\\1", t)
    t = _re.sub(r"[*_#`>]", "", t)
    t = _re.sub(r"^\\s*[-\\u2022]\\s*", "", t, flags=_re.M)
    t = "".join(
        ch for ch in t
        if not (0x1F000 <= ord(ch) <= 0x1FAFF
                or 0x2600 <= ord(ch) <= 0x27BF
                or ord(ch) in (0xFE0F, 0x200D)))
    t = _re.sub(r"\\s+", " ", t).strip()
    if len(t) > 700:
        cut = t[:700]
        end = max(cut.rfind(". "), cut.rfind("! "),
                  cut.rfind("? "))
        t = cut[:end + 1] if end > 200 else cut
    return t


def speak(text):
    key = _api_key()
    if not key:
        return b"", ("No Deepgram API key found. Add "
                     "DEEPGRAM_API_KEY to .env or Streamlit "
                     "Secrets.")
    clean = _speech_text(text)
    if not clean:
        return b"", ""
    try:
        resp = requests.post(
            _SPEAK_URL,
            params=_SPEAK_PARAMS,
            headers={"Authorization": "Token " + key,
                     "Content-Type": "application/json"},
            json={"text": clean},
            timeout=60,
        )
    except Exception as exc:
        return b"", "Could not reach the voice service: " + str(exc)
    if resp.status_code != 200:
        return b"", ("The voice service answered with status "
                     + str(resp.status_code) + ".")
    return resp.content, ""
'''

VOICE_ANCHOR = '    return (text or "").strip(), ""'

# ------------------------------------------------------------------ app.py
APP_PAIRS = [
    # 1. import speak next to transcribe
    (
        "from src.voice import transcribe as _transcribe_voice",
        "from src.voice import transcribe as _transcribe_voice\n"
        "from src.voice import speak as _speak_voice",
    ),
    # 2. header avatar: soft mint pulse while she is speaking
    (
        '        with _head_l:\n'
        '            if _MIRA_AVATAR:\n'
        '                st.image(_MIRA_AVATAR, width=44)\n'
        '            st.markdown("**Mira**")',
        '        with _head_l:\n'
        '            _mira_saying = st.session_state.get("mira_say")\n'
        '            if _MIRA_AVATAR and _mira_saying:\n'
        '                try:\n'
        '                    import base64 as _b64\n'
        '                    _img64 = _b64.b64encode(\n'
        '                        open(_MIRA_AVATAR, "rb").read()\n'
        '                    ).decode()\n'
        '                    _pulses = max(\n'
        '                        2, int(len(_mira_saying) / 16) + 2)\n'
        '                    st.markdown(\n'
        '                        "<style>@keyframes miraPulse"\n'
        '                        "{0%,100%{box-shadow:0 0 0 0 "\n'
        '                        "rgba(20,184,166,.45)}50%{box-shadow:"\n'
        '                        "0 0 0 12px rgba(20,184,166,0)}}"\n'
        '                        "</style>"\n'
        '                        "<img src=\'data:image/png;base64,"\n'
        '                        + _img64 + "\' style=\'width:44px;"\n'
        '                        "border-radius:24%;animation:"\n'
        '                        "miraPulse 1.2s ease-in-out "\n'
        '                        + str(_pulses) + "\'>",\n'
        '                        unsafe_allow_html=True)\n'
        '                except Exception:\n'
        '                    st.image(_MIRA_AVATAR, width=44)\n'
        '            elif _MIRA_AVATAR:\n'
        '                st.image(_MIRA_AVATAR, width=44)\n'
        '            st.markdown("**Mira**")',
    ),
    # 3. voice on/off toggle under the panel header divider
    (
        '        st.divider()\n'
        '        if not st.session_state["panel_msgs"]:',
        '        st.divider()\n'
        '        st.toggle("\\U0001F50A Mira speaks her replies",\n'
        '                  key="mira_voice_on", value=True)\n'
        '        if not st.session_state["panel_msgs"]:',
    ),
    # 4. speak-and-play block, right before the message form
    (
        '        with st.form("panel_form", clear_on_submit=True):',
        '        _say_text = st.session_state.pop("mira_say", None)\n'
        '        if _say_text and st.session_state.get(\n'
        '                "mira_voice_on", True):\n'
        '            _audio, _speak_err = _speak_voice(_say_text)\n'
        '            if _audio:\n'
        '                try:\n'
        '                    st.audio(_audio, format="audio/mp3",\n'
        '                             autoplay=True)\n'
        '                except TypeError:\n'
        '                    st.audio(_audio, format="audio/mp3")\n'
        '            elif _speak_err:\n'
        '                st.caption("\\U0001F507 " + _speak_err)\n'
        '        with st.form("panel_form", clear_on_submit=True):',
    ),
    # 5. typed reply path: queue the reply for speaking
    (
        '            st.session_state["panel_msgs"].append(\n'
        '                {"role": "assistant", "text": _reply})\n'
        '            st.rerun()',
        '            st.session_state["panel_msgs"].append(\n'
        '                {"role": "assistant", "text": _reply})\n'
        '            if st.session_state.get("mira_voice_on", True):\n'
        '                st.session_state["mira_say"] = _reply\n'
        '            st.rerun()',
    ),
    # 6. voice reply path: queue the reply for speaking
    (
        '                    st.session_state["panel_msgs"].append(\n'
        '                        {"role": "assistant",\n'
        '                         "text": _voice_reply})\n'
        '                    st.rerun()',
        '                    st.session_state["panel_msgs"].append(\n'
        '                        {"role": "assistant",\n'
        '                         "text": _voice_reply})\n'
        '                    if st.session_state.get(\n'
        '                            "mira_voice_on", True):\n'
        '                        st.session_state["mira_say"] = (\n'
        '                            _voice_reply)\n'
        '                    st.rerun()',
    ),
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
    if "def speak(" in voice:
        print("ABORT - voice.py already has speak()")
        return 1
    for old, _new in APP_PAIRS:
        if app.count(old) != 1:
            print("ABORT - app.py anchor found " +
                  str(app.count(old)) + " times (need 1): " +
                  old.split("\n")[0][:70])
            return 1

    # --- apply
    if not voice.endswith("\n"):
        voice += "\n"
    voice = voice + VOICE_ADD.lstrip("\n")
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

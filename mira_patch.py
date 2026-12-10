"""mira_patch.py - give the assistant her name and face: Mira.

Run from the project root (the accounting-ai-agent folder):

    .venv/bin/python mira_patch.py

What it changes:
  src/chat.py  - the RULES prompt now introduces the assistant as
                 Mira, warm and encouraging, with the house rule
                 "I draft - you decide" in her own words.
  src/app.py   - the floating pill becomes "Ask Mira"; the panel
                 header shows her avatar (src/mira_avatar.png) and
                 name; her greeting introduces her; her chat
                 messages carry her avatar.

Every replacement is anchored on an exact string that must appear
exactly once. If any anchor is missing, the script aborts and
changes NOTHING.
"""

import io
import os
import sys

CHAT_PATH = os.path.join("src", "chat.py")
APP_PATH = os.path.join("src", "app.py")


def load(path):
    with io.open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def apply_all(text, pairs, label):
    for old, _new in pairs:
        count = text.count(old)
        if count != 1:
            print("ABORT: anchor found %d times (need exactly 1) "
                  "in %s:\n---\n%s\n---" % (count, label, old))
            sys.exit(1)
    for old, new in pairs:
        text = text.replace(old, new)
    return text


CHAT_PAIRS = [
    (
        '    "You are a helpful assistant inside an accounting agent. "\n',
        '    "You are Mira, the friendly AI assistant inside an "\n'
        '    "accounting agent. If anyone asks your name or who you "\n'
        '    "are, say: I am Mira. You are warm and encouraging. "\n'
        '    "You draft and suggest - the accountant reviews and "\n'
        '    "decides; you never post, send, or change anything "\n'
        '    "yourself. "\n',
    ),
]

APP_PAIRS = [
    # 1. Avatar path helper + the pill becomes "Ask Mira".
    (
        'if not st.session_state["panel_open"]:\n'
        '    if st.button("\\U0001F4AC AI Assistant", key="panel_open_btn",\n'
        '                 help="Open the AI assistant"):\n',
        '_MIRA_AVATAR = os.path.join(\n'
        '    os.path.dirname(os.path.abspath(__file__)),\n'
        '    "mira_avatar.png")\n'
        'if not os.path.exists(_MIRA_AVATAR):\n'
        '    _MIRA_AVATAR = None\n'
        '\n'
        'if not st.session_state["panel_open"]:\n'
        '    if st.button("\\U0001F4AC Ask Mira", key="panel_open_btn",\n'
        '                 help="Chat with Mira, your AI assistant"):\n',
    ),
    # 2. Panel header: her face and name.
    (
        '        with _head_l:\n'
        '            st.markdown("**\\U0001F9FE AI Assistant**")\n'
        '            st.caption("\\U0001F7E2 Ready to help")\n',
        '        with _head_l:\n'
        '            if _MIRA_AVATAR:\n'
        '                st.image(_MIRA_AVATAR, width=44)\n'
        '            st.markdown("**Mira**")\n'
        '            st.caption("\\U0001F7E2 Your AI assistant"\n'
        '                       " - ready to help")\n',
    ),
    # 3. Her greeting introduces her, with her avatar.
    (
        '            with st.chat_message("assistant"):\n'
        '                st.write("Hi! \\U0001F44B I\'m your AI assistant. "\n',
        '            with st.chat_message("assistant", avatar=_MIRA_AVATAR):\n'
        '                st.write("Hi! \\U0001F44B I\'m Mira, your AI assistant. "\n',
    ),
    # 4. Her replies carry her avatar.
    (
        '        for _msg in st.session_state["panel_msgs"]:\n'
        '            with st.chat_message(_msg["role"]):\n'
        '                st.write(_msg["text"])\n',
        '        for _msg in st.session_state["panel_msgs"]:\n'
        '            _m_avatar = (_MIRA_AVATAR\n'
        '                         if _msg["role"] == "assistant" else None)\n'
        '            with st.chat_message(_msg["role"], avatar=_m_avatar):\n'
        '                st.write(_msg["text"])\n',
    ),
    # 5. Dashboard tools row points to her by name.
    (
        '            "\U0001F4AC  **AI Assistant**\\n"\n',
        '            "\U0001F4AC  **Ask Mira**\\n"\n',
    ),
]


def main():
    chat = load(CHAT_PATH)
    app = load(APP_PATH)
    new_chat = apply_all(chat, CHAT_PAIRS, "chat.py")
    new_app = apply_all(app, APP_PAIRS, "app.py")
    with io.open(CHAT_PATH, "w", encoding="utf-8") as fh:
        fh.write(new_chat)
    with io.open(APP_PATH, "w", encoding="utf-8") as fh:
        fh.write(new_app)
    print("PATCHED OK - chat.py %d -> %d bytes; app.py %d -> %d bytes"
          % (len(chat.encode("utf-8")), len(new_chat.encode("utf-8")),
             len(app.encode("utf-8")), len(new_app.encode("utf-8"))))


if __name__ == "__main__":
    main()

"""v96 - The Claude-style left menu: new chat, recent chats, account.

app.py calls these. The database work is in src/chat_store.py.

- Signed in, database ready: chats are saved and listed.
- Signed in, no database yet: chats work, and the menu says plainly
  that they are not saved.
- Demo visitor: nothing is ever saved. Only a daily count is kept,
  shared by all demo visitors, because every question is paid for
  with the owner's API key.
- If the database is down, chat keeps working for this session and
  the user is told the chat is not being saved.
"""

import html

import streamlit as st

from src import chat_store as _cs

_DEMO = "demo"


def _number(name, default):
    """A limit from [mira] in Secrets, or the default."""
    try:
        return max(0, int(st.secrets["mira"].get(name, default)))
    except Exception:
        return default


def _field(name):
    try:
        value = st.user.get(name)
    except Exception:
        return ""
    return value.strip() if isinstance(value, str) else ""


def signed_in():
    try:
        return bool(st.user.is_logged_in)
    except Exception:
        return False


def user_key():
    """issuer|subject, or None for a demo visitor."""
    if not signed_in():
        return None
    issuer, subject = _field("iss"), _field("sub")
    return f"{issuer}|{subject}" if issuer and subject else None


@st.cache_resource(show_spinner=False)
def _store_for(url):
    return _cs.ChatStore(url)


def _store():
    # v99: [database] url stays the first choice, but
    # when it is absent (or unusable) fall back to the
    # Client Portal's [neon] database_url - the one
    # connection string the app is actually configured
    # with - so chat saving works wherever the portal's
    # storage works, instead of silently never saving.
    for block, key in (("database", "url"),
                       ("neon", "database_url")):
        try:
            url = str(st.secrets[block][key]).strip()
        except Exception:
            continue
        if url.startswith(("postgresql://", "postgres://")):
            return _store_for(url)
    return None


def _recent_chats(store, user):
    """v100 (smoothness): the sidebar renders on
    EVERY rerun, and recent_chats() is a live Neon
    round-trip - so an unrelated click anywhere in
    the app used to cost a database query just to
    redraw the same Recents list. The list is now
    cached in the session after the first read and
    re-read only after something that can change it:
    add() (a send creates a chat or moves it to the
    top) and the two delete paths drop the cache.
    A StoreError propagates uncached, exactly as
    before, so the callers' failure handling is
    unchanged."""
    cached = st.session_state.get("mira_recents_cache")
    if cached is not None and cached[0] == user:
        return cached[1]
    chats = store.recent_chats(user)
    st.session_state["mira_recents_cache"] = (user, chats)
    return chats


def _drop_recents_cache():
    st.session_state.pop("mira_recents_cache", None)


def _failed():
    st.session_state["mira_save_failed"] = True


def _start():
    """Once per session: make sure this user has a row."""
    store, user = _store(), user_key()
    if not store or not user:
        return None, None
    if st.session_state.get("mira_user_row") != user:
        try:
            store.touch_user(user, _field("email"), _field("name"))
            st.session_state["mira_user_row"] = user
        except _cs.StoreError:
            _failed()
            return None, None
    return store, user


# --- messages --------------------------------------------------------
def add(role, text):
    """Put one message in the open chat, and save it if possible."""
    st.session_state["panel_msgs"].append({"role": role, "text": text})
    store, user = _start()
    if not store:
        return
    # v100: a send can create a chat or move it to
    # the top of Recents - drop the cached list so
    # this run's sidebar render re-reads it once.
    _drop_recents_cache()
    try:
        chat = st.session_state.get("mira_chat_id")
        if chat and store.add_message(user, chat, role, text):
            st.session_state.pop("mira_save_failed", None)
            return
        # First message, or the chat was deleted in another tab, or
        # an earlier save failed: write everything on screen.
        turns = st.session_state["panel_msgs"]
        first = next((m["text"] for m in turns if m["role"] == "user"), text)
        chat = store.new_chat(user, _cs.make_title(first))
        for turn in turns:
            store.add_message(user, chat, turn["role"], turn["text"])
        st.session_state["mira_chat_id"] = chat
        st.session_state.pop("mira_save_failed", None)
        half = st.session_state.pop("mira_chat_partial", None)
        if half:
            store.delete_chat(user, half)
    except _cs.StoreError:
        # Forget the half-saved chat; the next message saves it whole.
        old = st.session_state.pop("mira_chat_id", None)
        if old:
            st.session_state["mira_chat_partial"] = old
        _failed()


def blocked():
    """Count one question. Returns a message when the limit is hit."""
    if signed_in():
        who, limit = user_key(), _number("daily_chat_limit", 40)
        note = (f"You have used today's {limit} questions. "
                "They start again tomorrow.")
        session_cap = limit
    else:
        who, limit = _DEMO, _number("demo_daily_limit", 100)
        session_cap = _number("demo_visit_limit", 8)
        note = ("That is the end of the free demo questions. "
                "Sign in to keep chatting with Mira.")
    used = st.session_state.get("mira_asked", 0)
    if used >= session_cap:
        return note
    store = _store()
    if store and who:
        try:
            if not store.use_one(who, limit):
                return note
        except _cs.StoreError:
            pass  # the session cap above still holds
    st.session_state["mira_asked"] = used + 1
    return None


# --- the menu ----------------------------------------------------------
def _clear():
    for key in ("mira_chat_id", "mira_chat_partial", "mira_attachment",
                "mira_say", "mira_save_failed", "mira_delete_ask"):
        st.session_state.pop(key, None)
    st.session_state["panel_msgs"] = []
    # v100: every path that clears the open chat can
    # also have changed the saved list (delete does;
    # open/new merely cost one fresh read) - drop the
    # Recents cache so the sidebar re-reads once.
    _drop_recents_cache()


def begin_new_chat():
    """Forget the chat another surface left open, so the
    next add() starts a NEW chat: its id, its on-screen
    messages and its transient flags go. Two things
    survive on purpose: the attachment (the greeting
    box's + flow attaches a file BEFORE the question is
    asked, so the file belongs to the new chat, not the
    old one) and mira_chat_partial (add() still needs it
    to delete a half-saved chat on its next full save).

    The greeting home's send paths call this first:
    typing in the home box always starts a new
    conversation (Claude's model), even when a chat was
    opened from RECENTS into the panel earlier and the
    panel was then closed without pressing New -
    _clear() runs only on New / open / delete, so
    without this the home box silently continued the
    old chat and saved the new question into it."""
    for key in ("mira_chat_id", "mira_say",
                "mira_save_failed", "mira_delete_ask"):
        st.session_state.pop(key, None)
    st.session_state["panel_msgs"] = []


def _new_chat():
    _clear()
    st.session_state["panel_open"] = True


def _open_chat(chat):
    store, user = _start()
    if not store:
        return
    try:
        turns = store.messages(user, chat)
    except _cs.StoreError:
        _failed()
        return
    _clear()
    st.session_state["panel_msgs"] = turns
    st.session_state["mira_chat_id"] = chat if turns else None
    st.session_state["panel_open"] = True


def _delete_open_chat():
    store, user = _start()
    chat = st.session_state.get("mira_chat_id")
    try:
        if store and chat:
            store.delete_chat(user, chat)
        _clear()
    except _cs.StoreError:
        _failed()


def _delete_everything():
    store, user = _start()
    try:
        if store:
            store.delete_all_chats(user)
            _clear()
    except _cs.StoreError:
        _failed()


def menu_chats():
    """New chat and the recent list, at the top of the left menu."""
    st.markdown(
        '<style>[data-testid="stSidebar"] [class*="st-key-nav_btn_"] '
        'button, [data-testid="stSidebar"] [class*="st-key-nav_btn_"] '
        'button > div { justify-content: flex-start !important; '
        'text-align: left !important; }'
        '[class*="st-key-mira_delete_btn"] button { '
        'background: transparent !important; box-shadow: none !important; '
        'border: none !important; padding: 0 !important; '
        'min-height: 2rem !important; }'
        '[class*="st-key-mira_delete_btn"] button p { '
        'color: #5b4a42 !important; font-size: 0.85rem; }</style>',
        unsafe_allow_html=True)
    st.button("＋ New chat", key="nav_btn_newchat", on_click=_new_chat,
              width="stretch")
    store, user = _start()
    if not store:
        return
    try:
        chats = _recent_chats(store, user)
    except _cs.StoreError:
        _failed()
        st.caption("Your saved chats can't be reached right now.")
        return
    if not chats:
        return
    st.caption("Recent chats")
    current = st.session_state.get("mira_chat_id")
    for chat in chats:
        # Escape what Streamlit would read as formatting.
        label = "".join("\\" + c if c in r"\`*_{}[]()#+-.!|~:$<>" else c
                        for c in chat["title"])
        st.button(label, key="nav_btn_chat_" + chat["id"],
                  type=("primary" if chat["id"] == current
                        and st.session_state.get("panel_open")
                        else "secondary"),
                  on_click=_open_chat, args=(chat["id"],), width="stretch")


def recent_chat_buttons():
    """v97 (Option A): the saved-chats list only - no New
    button, no heading - for the Claude-style shell
    (src/layout_shell.py), which supplies its own RECENTS
    heading and its own New button wired to _new_chat.
    Same store, same button keys, same open behaviour as
    the list inside menu_chats(). Returns how many chat
    buttons were rendered (0 when there is no store, the
    store is unreachable, or the user has no saved chats),
    so the shell can decide whether to show its empty
    caption."""
    store, user = _start()
    if not store:
        return 0
    try:
        chats = _recent_chats(store, user)
    except _cs.StoreError:
        _failed()
        st.caption("Your saved chats can't be reached right now.")
        return 0
    current = st.session_state.get("mira_chat_id")
    for chat in chats:
        # Escape what Streamlit would read as formatting.
        label = "".join("\\" + c if c in r"\`*_{}[]()#+-.!|~:$<>" else c
                        for c in chat["title"])
        st.button(label, key="nav_btn_chat_" + chat["id"],
                  type=("primary" if chat["id"] == current
                        and st.session_state.get("panel_open")
                        else "secondary"),
                  on_click=_open_chat, args=(chat["id"],), width="stretch")
    return len(chats)


def saved_data_controls():
    """v97 (Option A): the saved-data status line and the
    "My saved data" expander from account_card(), for the
    Claude-style shell's user area (the shell draws its own
    identity chip and owns the Log out button, so
    account_card() itself is no longer rendered). Same
    behaviour as in account_card(): nothing for a demo
    visitor, a plain caption when chats are not saved yet,
    otherwise the expander with Delete all my chats."""
    if not signed_in():
        return
    if _store() is None:
        st.caption("Chats aren't saved yet.")
    elif user_key():
        with st.expander("My saved data"):
            st.caption("Mira saves your name, email, chat text and daily "
                       "question count. Attached files are not saved.")
            sure = st.checkbox("Yes, delete all my chats",
                               key="mira_delete_all_ok")
            st.button("Delete all my chats", key="mira_delete_all",
                      disabled=not sure, on_click=_delete_everything,
                      width="stretch")


def panel_tools():
    """The status line and delete button inside the open chat."""
    if st.session_state.get("mira_save_failed"):
        st.caption("⚠ This chat isn't being saved right now. "
                   "Mira will try again with your next message.")
    if not (user_key() and st.session_state.get("mira_chat_id")):
        return
    if st.session_state.get("mira_delete_ask"):
        st.caption("Delete this chat for good?")
        left, right = st.columns(2)
        left.button("Yes, delete", key="mira_delete_yes",
                    on_click=_delete_open_chat, width="stretch")
        right.button("Keep it", key="mira_delete_no", width="stretch",
                     on_click=lambda: st.session_state.pop(
                         "mira_delete_ask", None))
    else:
        st.button("🗑 Delete this chat", key="mira_delete_btn",
                  on_click=lambda: st.session_state.update(
                      mira_delete_ask=True))


# --- the person ----------------------------------------------------------
def display_name():
    if not signed_in():
        return "Demo visitor"
    return _field("name") or _field("email") or "Signed in"


def initials():
    """Two letters for the round badge, already safe for HTML."""
    if not signed_in():
        return "?"
    parts = display_name().split("@")[0].replace(".", " ").split()
    letters = (parts[0][0] + (parts[-1][0] if len(parts) > 1 else "")
               ) if parts else "?"
    return html.escape(letters.upper())


def account_card():
    """Who is signed in, at the bottom of the left menu."""
    second = _field("email") if signed_in() else "Nothing is saved"
    st.markdown(
        '<div style="display:flex;align-items:center;gap:10px;'
        'margin-top:14px;padding-top:12px;'
        'border-top:1px solid rgba(255,255,255,0.25);">'
        '<div style="background:#4D7CFE;color:#fff;border-radius:999px;'
        'width:38px;height:38px;flex:0 0 38px;display:flex;'
        'align-items:center;justify-content:center;font-weight:700;">'
        + initials() + '</div><div style="min-width:0;">'
        '<div style="color:#fff;font-weight:600;overflow-wrap:anywhere;">'
        + html.escape(display_name()) + '</div>'
        '<div style="color:#C9D7FC;font-size:0.8rem;'
        'overflow-wrap:anywhere;">' + html.escape(second)
        + '</div></div></div>', unsafe_allow_html=True)
    if not signed_in():
        # OPTIONAL FIX (v97, Lovish's call - see the push
        # manifest): live src/auth_gate.py defines neither
        # leave_demo nor sign_in_ready, so this bare import
        # raised ImportError in every not-signed-in session
        # that rendered the card. Guarded: when the helpers
        # are absent the card simply shows no Sign in
        # button - the same thing it does when sign-in is
        # not ready - instead of crashing the run.
        try:
            from src.auth_gate import leave_demo, sign_in_ready
        except ImportError:
            leave_demo = None

            def sign_in_ready():
                return False

        if sign_in_ready():
            st.button("Sign in", key="mira_demo_sign_in",
                      on_click=leave_demo, width="stretch")
        return
    if _store() is None:
        st.caption("Chats aren't saved yet.")
    elif user_key():
        with st.expander("My saved data"):
            st.caption("Mira saves your name, email, chat text and daily "
                       "question count. Attached files are not saved.")
            sure = st.checkbox("Yes, delete all my chats",
                               key="mira_delete_all_ok")
            st.button("Delete all my chats", key="mira_delete_all",
                      disabled=not sure, on_click=_delete_everything,
                      width="stretch")
    # v97: no Log out button here. The Claude-style shell
    # (src/layout_shell.py) owns the app's one Log out
    # button, key mira_logout - two buttons with that key
    # in one run crashed the app on Jan 1, 2027
    # (StreamlitDuplicateElementKey). See the v97 NOTES.

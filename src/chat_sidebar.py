"""v96 - The Claude-style left menu: new chat, recent chats, account.

app.py calls these. The database work is in src/chat_store.py.

- Signed in, database ready: chats are saved and listed.
- Signed in, no database yet, or a wrong setting: chats work, and
  the menu says that they are not saved and why (v97).
- After a refresh or on a second device, the chat from the last 12
  hours is opened again. Older ones are in the menu (v97).
- Demo visitor: nothing is ever saved. Only a daily count is kept,
  shared by all demo visitors, because every question is paid for
  with the owner's API key.
- If the database is down, chat keeps working for this session and
  the user is told the chat is not being saved. Each message has its
  own id and a "saved" mark, so the next click saves whatever is
  still missing, once.
"""

import html
import os
import uuid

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
def _store_for(url, _version):
    return _cs.ChatStore(url)


def _secret(*path):
    try:
        value = st.secrets
        for name in path:
            value = value[name]
        return value if isinstance(value, str) else ""
    except Exception:
        return ""


def _database_url():
    """(url, None), or (None, why there is none)."""
    raw = (_secret("database", "url")
           or _secret("connections", "neon", "url")
           or _secret("DATABASE_URL")
           or os.getenv("DATABASE_URL"))
    return _cs.read_url(raw)


def _store():
    url, _why = _database_url()
    # The class is part of the cache key: after an update, an old
    # store would raise the old StoreError, which nothing here catches.
    return _store_for(url, id(_cs.ChatStore)) if url else None


def _failed(err):
    """Keep the reason for the screen, and log it once for the owner."""
    if st.session_state.get("mira_db_error") != err.reason:
        print("Mira is not saving chats: " + _cs.REASONS[err.reason])
    st.session_state["mira_db_error"] = err.reason


def _worked():
    st.session_state.pop("mira_db_error", None)


def _check_person():
    """Never carry one person's open chat over to another person."""
    now = user_key() or _DEMO
    before = st.session_state.get("mira_chat_owner")
    if before is not None and before != now:
        _clear()
        for key in ("mira_user_row", "mira_restored", "mira_asked"):
            st.session_state.pop(key, None)
    st.session_state["mira_chat_owner"] = now


def _start():
    """Once per session: make sure this user has a row."""
    _check_person()
    store, user = _store(), user_key()
    if not store or not user:
        return None, None
    if st.session_state.get("mira_user_row") != user:
        try:
            store.touch_user(user, _field("email"), _field("name"))
            st.session_state["mira_user_row"] = user
        except _cs.StoreError as err:
            _failed(err)
            return None, None
    return store, user


# --- messages --------------------------------------------------------
def _unsaved():
    return [m for m in st.session_state.get("panel_msgs") or []
            if not m.get("saved")]


def _save_pending(store, user):
    """Save every message on screen that is not saved yet."""
    waiting = _unsaved()
    if not waiting:
        return
    try:
        chat = st.session_state.get("mira_chat_id")
        made = False
        for turn in waiting:
            turn.setdefault("id", str(uuid.uuid4()))
            if chat and store.add_message(
                    user, chat, turn["role"], turn["text"], turn["id"]):
                turn["saved"] = True
                continue
            if made:
                raise _cs.StoreError("other")
            # The first message, or this chat was deleted in another
            # tab. What was deleted stays deleted: only the messages
            # that were never saved go into the new chat.
            first = next((m["text"] for m in waiting
                          if m["role"] == "user"), turn["text"])
            chat = store.new_chat(user, _cs.make_title(first))
            st.session_state["mira_chat_id"] = chat
            made = True
            if not store.add_message(
                    user, chat, turn["role"], turn["text"], turn["id"]):
                raise _cs.StoreError("other")
            turn["saved"] = True
        _worked()
    except _cs.StoreError as err:
        _failed(err)


def add(role, text):
    """Put one message in the open chat, and save it if possible."""
    _check_person()
    st.session_state.setdefault("panel_msgs", []).append(
        {"id": str(uuid.uuid4()), "role": role, "text": text})
    store, user = _start()
    if store:
        _save_pending(store, user)


def _restore(store, user):
    """After a refresh, put the latest chat back. Once per session."""
    if st.session_state.get("mira_restored"):
        return
    if st.session_state.get("panel_msgs"):
        st.session_state["mira_restored"] = True
        return
    try:
        chat = store.latest_chat(user)
        turns = store.messages(user, chat) if chat else []
    except _cs.StoreError as err:
        _failed(err)
        return
    st.session_state["mira_restored"] = True
    if turns:
        st.session_state["panel_msgs"] = turns
        st.session_state["mira_chat_id"] = chat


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
    for key in ("mira_chat_id", "mira_attachment", "mira_say",
                "mira_delete_ask"):
        st.session_state.pop(key, None)
    st.session_state["panel_msgs"] = []


def _new_chat():
    _clear()
    st.session_state["mira_restored"] = True
    st.session_state["panel_open"] = True


def _open_chat(chat):
    store, user = _start()
    if not store:
        return
    try:
        turns = store.messages(user, chat)
    except _cs.StoreError as err:
        _failed(err)
        return
    _clear()
    st.session_state["panel_msgs"] = turns
    st.session_state["mira_chat_id"] = chat if turns else None
    st.session_state["panel_open"] = True


def _delete_open_chat():
    """Clear the screen only once the saved copy is really gone."""
    chat = st.session_state.get("mira_chat_id")
    store, user = _start()
    try:
        if chat:
            if not store:
                raise _cs.StoreError(
                    st.session_state.get("mira_db_error", "missing"))
            store.delete_chat(user, chat)
        _clear()
    except _cs.StoreError as err:
        _failed(err)
        st.session_state["mira_delete_failed"] = True


def _delete_everything():
    store, user = _start()
    try:
        if not store:
            raise _cs.StoreError(
                st.session_state.get("mira_db_error", "missing"))
        store.delete_all_chats(user)
        _clear()
        st.session_state["mira_restored"] = True
    except _cs.StoreError as err:
        _failed(err)
        st.session_state["mira_delete_failed"] = True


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
    if st.session_state.pop("mira_delete_failed", None):
        st.warning("That was not deleted, because your saved chats "
                   "can't be reached. Please try again in a minute.")
    store, user = _start()
    if not store:
        if user_key() and _store():
            st.caption("Your saved chats can't be reached right now.")
        return
    _save_pending(store, user)
    _restore(store, user)
    try:
        chats = store.recent_chats(user)
    except _cs.StoreError as err:
        _failed(err)
        st.caption("Your saved chats can't be reached right now.")
        return
    if not _unsaved():
        _worked()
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


def panel_tools():
    """The status line and delete button inside the open chat."""
    if user_key() and _unsaved():
        st.caption("⚠ This chat isn't saved right now. " + (
            "Mira will try again with your next message." if _store()
            else "Saving isn't set up yet."))
    elif user_key() and _store():
        st.caption("Chats are saved to your account. Leave out full "
                   "bank account and Social Security numbers.")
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
        from src.auth_gate import leave_demo, sign_in_ready

        if sign_in_ready():
            st.button("Sign in", key="mira_demo_sign_in",
                      on_click=leave_demo, width="stretch")
        return
    why = _database_url()[1] or st.session_state.get("mira_db_error")
    if why:
        st.caption("⚠ Chats aren't being saved. For the app's owner: "
                   + _cs.REASONS[why] + ".")
    if _store() is not None and user_key():
        with st.expander("My saved data"):
            st.caption("Mira saves your name, email, chat text and daily "
                       "question count in a cloud database (Neon). "
                       "Attached files and live calls are not saved. "
                       "Other users can't see your chats, but the "
                       "person who runs Mira can open the database. "
                       "Chats stay until you delete them.")
            sure = st.checkbox("Yes, delete all my chats",
                               key="mira_delete_all_ok")
            st.button("Delete all my chats", key="mira_delete_all",
                      disabled=not sure, on_click=_delete_everything,
                      width="stretch")
    if st.button("Log out", key="mira_logout", width="stretch"):
        st.logout()

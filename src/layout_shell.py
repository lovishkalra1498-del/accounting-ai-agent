"""v97 - Claude-style shell for Mira (layout, theme, sidebar).

What this module is
-------------------
The v97 redesign Lovish approved on Jan 1, 2027 from his own
claude.ai screenshot (mockup: mira-layout-mockup-v2): a warm
cream shell, a left sidebar that reads like Claude's (wordmark,
New / Mira. / Search / Projects / Your library / More, then
MODULES, PINNED, RECENTS, and a user chip with the app's one
Log out button), and a home view whose top is a big serif
greeting plus one large ask box.

What it is NOT: a rewrite. Every page, the login gate
(src/auth_gate.py), the Neon store (src/db_store.py) and the
Mira panel / Call Mira machinery in app.py are untouched. This
module only paints the shell and renders the sidebar; page
routing still runs through app.py's session_state["_page"]
and the _nav_go callback, exactly as since v3.3.

Option A (Jan 1, 2027): the shell sidebar does not replace
the v96 saved-chats system, it hosts it. The "New" button
is chat_sidebar's own _new_chat (same key the v96 menu
used, nav_btn_newchat - it clears mira_chat_id and the
panel state, so a new chat really is new), the RECENTS
section renders chat_sidebar.recent_chat_buttons() (the
Neon-backed saved-chats list, same keys and open
behaviour as the old menu), and the user area ends with
chat_sidebar.saved_data_controls() (the "My saved data"
expander). The v96 group captions (_NAV_GROUPS in app.py:
Home / Skills / More) map onto the shell's structure -
MODULES is the Skills group, the "More" toggle holds the
More group - with identical destinations and nav keys.

Hard rules honoured here
------------------------
- Exactly ONE button with key="mira_logout" exists in the
  whole app, and it lives in the user chip below. (A second
  one, in the old auth gate, crashed the app on Jan 1, 2027
  with StreamlitDuplicateElementKey; the v96 fix removed the
  gate's copy. The ported chat_sidebar.py has likewise had
  its account_card() copy removed - account_card() is no
  longer rendered at all; the shell calls its saved-data
  helpers instead.)
- Nothing in this module emits elements into the main area
  before Part 10 of app.py (the v69 element-count rule that
  keeps the Call Mira card mounted). The greeting/hero are
  rendered by app.py's Dashboard branch, after Part 10.
- The theme CSS (SHELL_CSS) is emitted by app.py as the very
  last element of the run, the same "emitted last so it wins"
  pattern the v3.1 palette block already uses.

Design tokens (from the approved mockup)
-----------------------------------------
main bg #F7F4EC - sidebar #F2EEE4 - card #FFFDF8 -
border #E5DFCF - accent #D97757 - ink #1F1E1C - muted #8D887B.
Serif stack (wordmark, greeting, page titles):
Georgia, 'Times New Roman', Times, serif. UI text keeps
Streamlit's system sans.
"""

import datetime as _datetime
import html as _html

import streamlit as st

from src import chat_sidebar as _chats

# --- design tokens -------------------------------------------------
BG = "#F7F4EC"
SIDEBAR_BG = "#F2EEE4"
CARD = "#FFFDF8"
BORDER = "#E5DFCF"
ACCENT = "#D97757"
INK = "#1F1E1C"
MUTED = "#8D887B"
SERIF = "Georgia, 'Times New Roman', Times, serif"

# The seven module entries of the MODULES section:
# (sidebar label, existing page name in session_state["_page"],
#  the nav key that page has used since v3.3).
# "Fraud Review" is the label Lovish approved; the page itself
# is still called "Fraud Arena" inside the app - only the
# sidebar label changes.
MODULES = [
    ("⌂ Dashboard", "Dashboard", "nav_btn_dashboard"),
    ("▦ Month-End Close", "Month-End Close", "nav_btn_close"),
    ("⚖ Bank Reconciliation", "Bank Reconciliation", "nav_btn_bank"),
    ("▭ Credit Card Reconciliation", "Credit Card Reconciliation",
     "nav_btn_card"),
    ("✓ AP Review", "AP Review", "nav_btn_apreview"),
    ("⚑ Fraud Review", "Fraud Arena", "nav_btn_arena"),
    ("▣ Client Portal", "Client Portal", "nav_btn_portal"),
]

# Everything else the old sidebar listed, under "More" - same
# labels, same page names, same keys as _NAV_PAGES in app.py.
MORE_PAGES = [
    ("▤ Receipt Reader", "Receipt Reader", "nav_btn_receipts"),
    ("▥ Invoice Reader", "Invoice Reader", "nav_btn_invoices"),
    ("↩ Accounts Payable", "Accounts Payable", "nav_btn_ap"),
    ("↪ Accounts Receivable", "Accounts Receivable", "nav_btn_ar"),
    ("$ Payroll", "Payroll", "nav_btn_payroll"),
    ("↗ Reports", "Reports", "nav_btn_reports"),
    ("▲ Cash-Flow Lookahead", "Cash-Flow Lookahead",
     "nav_btn_cashflow"),
    ("✎ Teach Mira", "Teach Mira", "nav_btn_teach"),
    ("⚙ Settings", "Settings", "nav_btn_settings"),
]

# Page name -> sidebar label, for PINNED / RECENTS rows.
_PAGE_LABELS = {dest: label for label, dest, _k in
                MODULES + MORE_PAGES}
_PAGE_LABELS.update({
    "Client Portal": "▣ Client Portal",
    "Dashboard": "⌂ Dashboard",
})

# The "Commands Mira understands" text, unchanged from the
# pre-v97 sidebar expander.
_COMMANDS_HELP = (
    "- **open payroll** / **open month-end "
    "close** / **open bank reconciliation** / "
    "**open ap review** / **open dashboard** "
    "- any page by name (salary also means "
    "Payroll, bank rec also works)\n"
    "- **run the demo** - the 60-second demo "
    "rec, on the Dashboard\n"
    "- **run the 3-way match** - AP Review, "
    "run for you\n"
    "- **apply my bank statement** / **upload "
    "my receipts** - Mira opens the right "
    "page; the browser still needs your one "
    "tap on the uploader to pick the file\n"
    "- **review this page** - where to find "
    "the Reviewer\n"
    "- The same commands work as a message "
    "in Mira's chat panel, and out loud on a "
    "call with her - say **open payroll** "
    "and she opens the page; the call stays "
    "connected\n"
    "Every command is written to Mira's tool "
    "log. AI drafts - you review and decide.")

_ASTERISK_SVG = (
    '<svg width="{s}" height="{s}" viewBox="0 0 24 24" '
    'fill="none" stroke="' + ACCENT + '" stroke-width="3.2" '
    'stroke-linecap="round" aria-hidden="true">'
    '<path d="M12 3v18M4.2 7.5l15.6 9M19.8 7.5l-15.6 9"/></svg>')


def _asterisk(size_px):
    return _ASTERISK_SVG.format(s=size_px)


# --- identity + greeting --------------------------------------------

def _now_local():
    """The app's home timezone is Lovish's (US Eastern);
    Streamlit Cloud servers run on UTC, which would put
    the greeting hours off. Falls back to naive local
    time if zoneinfo is unavailable."""
    try:
        from zoneinfo import ZoneInfo

        return _datetime.datetime.now(ZoneInfo("America/New_York"))
    except Exception:
        return _datetime.datetime.now()


def user_identity():
    """(display name, first name, signed-in?) for the
    greeting and the user chip. Reads st.user the same
    guarded way src/auth_gate.py does; never raises.
    Fallbacks keep the demo door (no auth configured,
    Lovish testing) personal: name -> email prefix ->
    "Lovish Kalra"."""
    name = None
    email = None
    signed_in = False
    try:
        signed_in = bool(st.user.is_logged_in)
    except Exception:
        signed_in = False
    if signed_in:
        try:
            name = getattr(st.user, "name", None) or None
        except Exception:
            name = None
        try:
            email = getattr(st.user, "email", None) or None
        except Exception:
            email = None
    display = name or email or "Lovish Kalra"
    if name:
        first = name.split()[0]
    elif email:
        first = email.split("@")[0].split(".")[0].title() or "Lovish"
    else:
        first = "Lovish"
    return display, first, signed_in


def greeting_text(first_name, now=None):
    """Time/season-aware greeting for the home view.
    Jan 1 gets the holiday variant Lovish asked for
    ("Happy New Year, Lovish"); every other day it is
    Good morning / afternoon / evening by the hour."""
    if now is None:
        now = _now_local()
    if now.month == 1 and now.day == 1:
        return "Happy New Year, " + first_name
    if now.hour < 12:
        return "Good morning, " + first_name
    if now.hour < 17:
        return "Good afternoon, " + first_name
    return "Good evening, " + first_name


def render_greeting():
    """The big serif greeting at the top of the home
    (Dashboard) view. Pure presentation - one markdown
    element, emitted by app.py's Dashboard branch."""
    _display, first, _signed_in = user_identity()
    st.markdown(
        '<div class="mira-greeting">'
        + _asterisk(34)
        + "<span>" + _html.escape(greeting_text(first))
        + "</span></div>",
        unsafe_allow_html=True,
    )


# --- sidebar ----------------------------------------------------------

def _open_mira():
    """The "Mira." entry: open the assistant panel - the
    app's existing talk-to-Mira surface (chat + Call
    Mira), rendered by Part 10 of app.py."""
    st.session_state["panel_open"] = True


def _toggle(key):
    def _cb():
        st.session_state[key] = not st.session_state.get(key, False)

    return _cb


def _tracked_go(go, page):
    """Wrap app.py's _nav_go so PINNED / RECENTS can be
    built from real navigation: the destination is
    recorded most-recent-first (max 4) in
    session_state["shell_recents"]."""

    def _cb():
        go(page)
        recents = list(st.session_state.get("shell_recents") or [])
        if page in recents:
            recents.remove(page)
        recents.insert(0, page)
        st.session_state["shell_recents"] = recents[:4]

    return _cb


def _slug(page):
    return page.lower().replace(" ", "_").replace("-", "_")


def _pin_toggle(page):
    def _cb():
        pins = list(st.session_state.get("shell_pinned") or [])
        if page in pins:
            pins.remove(page)
        else:
            pins.append(page)
        st.session_state["shell_pinned"] = pins

    return _cb


def _section(label):
    st.markdown(
        '<div class="mira-side-section">' + label + "</div>",
        unsafe_allow_html=True,
    )


def _nav_button(label, dest, key, current_page, go,
                primary_never=False):
    st.button(
        label,
        key=key,
        type=("primary"
              if (not primary_never and current_page == dest)
              else "secondary"),
        on_click=_tracked_go(go, dest),
        width="stretch",
    )


def render_sidebar(*, current_page, go, cmd_handle):
    """Render the whole v97 sidebar. Call inside
    `with st.sidebar:` from app.py, in the same slot
    the pre-v97 sidebar block occupied (above Part 10).

    - go: app.py's _nav_go (sets session_state["_page"]).
    - cmd_handle: app.py's _cmd_handle, the on_change of
      the Command Mira input, so Search keeps the exact
      v83/v86 command behaviour.
    - The saved-chats system stays chat_sidebar's: New,
      the RECENTS chat list and the saved-data controls
      are its callbacks and renderers (Option A).
    """
    display, _first, signed_in = user_identity()

    # Wordmark: orange asterisk + serif "Mira".
    st.markdown(
        '<div class="mira-wordmark">' + _asterisk(22)
        + "<span>Mira</span></div>",
        unsafe_allow_html=True,
    )
    st.caption("AI drafts — you review and decide.")

    # --- top group: New / Mira. / Search / Projects /
    # Your library / More (Lovish's order, from his
    # claude.ai sidebar). ---
    # "New" is chat_sidebar's own new-chat action (Option
    # A): the same callback and the same key the v96 menu
    # used. It clears mira_chat_id, the partial-save and
    # attachment state and the panel messages, then opens
    # the panel - a genuinely new chat, never an append to
    # the previously open saved chat. (The staged shell's
    # own version cleared only the panel and kept
    # appending to the open chat; that is why edit 3 was
    # blocked until this wiring landed.)
    st.button("+ New", key="nav_btn_newchat",
              on_click=_chats._new_chat,
              width="stretch")
    # "Mira." - the talk-to-Mira entry. The label is
    # exactly "Mira." (Lovish, Jan 1 2027 - chosen over
    # "Mira Bot"); the shell CSS paints this one button
    # in the accent colour, dot included.
    st.button("Mira.", key="nav_mira", on_click=_open_mira,
              width="stretch")
    st.button("⌕ Search", key="nav_search",
              on_click=_toggle("shell_search_open"),
              width="stretch")
    if st.session_state.get("shell_search_open"):
        # The Command Mira bar, unchanged: same widget
        # key, same on_change handler, same show-once
        # notice, same help expander - it simply lives
        # under Search now instead of always showing.
        st.text_input(
            "Tell Mira what to do...",
            key="cmd_mira_input",
            placeholder="try: open payroll",
            on_change=cmd_handle,
            label_visibility="collapsed")
        _cmd_notice = st.session_state.get("cmd_notice")
        if _cmd_notice:
            if st.session_state.get(
                    "cmd_notice_kind") == "success":
                st.success(_cmd_notice)
            else:
                st.info(_cmd_notice)
            st.session_state.pop("cmd_notice", None)
            st.session_state.pop("cmd_notice_kind", None)
        with st.expander("Commands Mira understands"):
            st.markdown(_COMMANDS_HELP)
    # Projects / Your library have no native pages in
    # Mira; they land on the closest real surfaces -
    # Client Portal (each client is a project: its own
    # checklist and documents) and the Dashboard (the
    # workspace file: save / restore everything).
    _nav_button("▤ Projects", "Client Portal", "nav_projects",
                current_page, go, primary_never=True)
    _nav_button("▦ Your library", "Dashboard", "nav_library",
                current_page, go, primary_never=True)
    st.button("… More", key="nav_more",
              on_click=_toggle("shell_more_open"),
              width="stretch")
    if st.session_state.get("shell_more_open"):
        for _label, _dest, _key in MORE_PAGES:
            _nav_button(_label, _dest, _key, current_page, go)
        st.button("ⓘ Help & Support", key="nav_help",
                  on_click=_tracked_go(go, "Settings"),
                  width="stretch")
        st.button("✎ Feedback", key="nav_feedback",
                  on_click=_tracked_go(go, "Settings"),
                  width="stretch")

    # --- MODULES: the seven working pages, always
    # visible, wired to the real pages. ---
    _section("MODULES")
    for _label, _dest, _key in MODULES:
        _nav_button(_label, _dest, _key, current_page, go)

    # --- PINNED + RECENTS. PINNED holds pages the user
    # pinned from the page-recents below. RECENTS leads
    # with the real saved chats - the Neon-backed list
    # from chat_sidebar (Option A), with the same keys
    # and open behaviour the v96 menu had - and follows
    # with the last pages opened, each pinnable. ---
    _section("PINNED")
    _pins = list(st.session_state.get("shell_pinned") or [])
    if _pins:
        for _dest in _pins:
            _l, _r = st.columns([5, 1])
            with _l:
                st.button(
                    _PAGE_LABELS.get(_dest, _dest),
                    key="shell_pinned_" + _slug(_dest),
                    on_click=_tracked_go(go, _dest),
                    width="stretch")
            with _r:
                st.button(
                    "✕", key="shell_unpin_" + _slug(_dest),
                    on_click=_pin_toggle(_dest),
                    help="Unpin", width="stretch")
    else:
        st.caption("Nothing pinned yet — pin a recent "
                   "page to keep it here.")
    _section("RECENTS")
    _n_chats = _chats.recent_chat_buttons()
    _recents = list(st.session_state.get("shell_recents") or [])
    if _recents:
        for _dest in _recents:
            _l, _r = st.columns([5, 1])
            with _l:
                st.button(
                    _PAGE_LABELS.get(_dest, _dest),
                    key="shell_recent_" + _slug(_dest),
                    on_click=_tracked_go(go, _dest),
                    width="stretch")
            with _r:
                st.button(
                    "📌", key="shell_pin_" + _slug(_dest),
                    on_click=_pin_toggle(_dest),
                    help=("Unpin" if _dest in _pins
                          else "Pin"), width="stretch")
    elif not _n_chats:
        st.caption("Chats and pages you open will appear here.")

    st.caption(
        "Tip: import your bank statement on the Bank "
        "Reconciliation page first — the Receipt and "
        "Invoice readers pair against those bank lines.")

    # --- user chip + the app's ONE Log out button ---
    _initials = "".join(
        _w[0] for _w in display.split()[:2]).upper() or "M"
    st.markdown(
        '<div class="mira-user-chip">'
        '<div class="mira-user-avatar">' + _html.escape(_initials)
        + '</div><div class="mira-user-meta">'
        '<div class="mira-user-name">' + _html.escape(display)
        + '</div><div class="mira-user-sub">'
        + ("Accountant" if signed_in else "Demo visitor")
        + "</div></div></div>",
        unsafe_allow_html=True,
    )
    # The v96 saved-data status + "My saved data"
    # expander (Delete all my chats), rendered by
    # chat_sidebar so the store logic stays in one
    # place (Option A). Renders nothing for a demo
    # visitor.
    _chats.saved_data_controls()
    if signed_in:
        # key="mira_logout" must exist exactly once in
        # the whole app - this is that one button.
        if st.button("Log out", key="mira_logout",
                     width="stretch"):
            st.logout()
    else:
        st.caption("Demo entry — nothing is saved.")


# --- theme ------------------------------------------------------------

SHELL_CSS = """
<style>
/* v97 shell theme - warm cream, Claude-style. Emitted by
   app.py as the LAST element of the run so these rules win
   over the v3.1 palette and tools-card blocks at equal
   specificity (the same trick those blocks already use). */

/* Hide Streamlit's own chrome; the header stays only as a
   transparent strip so the sidebar collapse control keeps
   working. */
[data-testid="stToolbar"], [data-testid="stDecoration"],
[data-testid="stStatusWidget"], #MainMenu, footer {
    display: none !important; }
header[data-testid="stHeader"] {
    background: rgba(0, 0, 0, 0); }

.stApp, [data-testid="stAppViewContainer"] {
    background: #F7F4EC; }
.block-container {
    max-width: 1060px; padding-top: 2rem; }

/* Sidebar: cream, ink text (the v3.1 block painted it
   near-black with white text - same selectors, these
   rules come later and win). */
[data-testid="stSidebar"] {
    background: #F2EEE4;
    border-right: 1px solid #E5DFCF; }
[data-testid="stSidebar"] h1, [data-testid="stSidebar"] h2,
[data-testid="stSidebar"] h3, [data-testid="stSidebar"] p,
[data-testid="stSidebar"] label,
[data-testid="stSidebar"] [data-testid="stCaptionContainer"],
[data-testid="stSidebar"] [data-testid="stCaptionContainer"] * {
    color: #1F1E1C !important; }
[data-testid="stSidebar"] hr {
    border-color: #E5DFCF; }

/* Sidebar nav buttons: flat rows, cream hover, filled
   pill for the current page (type="primary"). */
[data-testid="stSidebar"] .stButton > button {
    background: transparent !important;
    border: none !important;
    box-shadow: none !important;
    color: #1F1E1C !important;
    font-weight: 500;
    justify-content: flex-start;
    text-align: left;
    border-radius: 10px;
    padding: 0.32rem 0.6rem;
    min-height: 0; }
[data-testid="stSidebar"] .stButton > button:hover {
    background: #EAE3D0 !important;
    color: #1F1E1C !important; }
[data-testid="stSidebar"] .stButton > button[kind="primary"],
[data-testid="stSidebar"] .stButton
    > button[data-testid="stBaseButton-primary"] {
    background: #E7DFC9 !important;
    color: #1F1E1C !important;
    font-weight: 600; }
/* "Mira." - the talk-to-Mira entry - in the accent
   colour (a native button label is one text run, so
   the whole label, dot included, takes the accent). */
[data-testid="stSidebar"] .st-key-nav_mira button {
    color: #D97757 !important;
    font-weight: 700; }
/* Pin / unpin mini-buttons sit in a narrow column. */
[data-testid="stSidebar"] [class*="st-key-shell_pin"] button,
[data-testid="stSidebar"] [class*="st-key-shell_unpin"] button {
    padding-left: 0.1rem; padding-right: 0.1rem;
    justify-content: center; }

/* Sidebar inputs + expander on cream. */
[data-testid="stSidebar"] [data-testid="stTextInput"] input {
    background: #FFFDF8 !important;
    border: 1px solid #E5DFCF;
    border-radius: 10px;
    color: #1F1E1C !important; }
[data-testid="stSidebar"] [data-testid="stExpander"] {
    background: transparent;
    border: 1px solid #E5DFCF;
    border-radius: 10px; }

.mira-wordmark {
    display: flex; align-items: center; gap: 0.5rem;
    font-family: Georgia, 'Times New Roman', Times, serif;
    font-size: 1.55rem; font-weight: 700; color: #1F1E1C;
    margin: 0.2rem 0 0.1rem 0; }
.mira-side-section {
    font-size: 0.72rem; font-weight: 700;
    letter-spacing: 0.09em; color: #8D887B;
    margin: 1.15rem 0 0.35rem 0; }
.mira-user-chip {
    display: flex; align-items: center; gap: 0.6rem;
    margin-top: 0.9rem; padding-top: 0.8rem;
    border-top: 1px solid #E5DFCF; }
.mira-user-avatar {
    background: #D97757; color: #ffffff;
    border-radius: 999px; width: 38px; height: 38px;
    flex: 0 0 38px; display: flex; align-items: center;
    justify-content: center; font-weight: 700; }
.mira-user-name {
    color: #1F1E1C; font-weight: 600; line-height: 1.2; }
.mira-user-sub {
    color: #8D887B; font-size: 0.8rem; line-height: 1.2; }

/* Quiet serif page title where the v3.2 gradient
   banner used to be (hidden on the home view). */
.mira-page-title {
    font-family: Georgia, 'Times New Roman', Times, serif;
    font-size: 1.3rem; color: #1F1E1C;
    margin: 0.1rem 0 0.7rem 0; }
.mira-page-title-home { display: none; }

/* Home hero: the greeting + the big ask box. */
.mira-greeting {
    display: flex; align-items: center;
    justify-content: center; gap: 0.7rem;
    font-family: Georgia, 'Times New Roman', Times, serif;
    font-size: 2.65rem; font-weight: 500; color: #1F1E1C;
    text-align: center; margin: 3rem 0 1.5rem 0; }
.st-key-home_hero {
    background: #FFFDF8;
    border: 1px solid #E5DFCF;
    border-radius: 20px;
    box-shadow: 0 12px 32px rgba(80, 55, 20, 0.07);
    max-width: 760px;
    margin: 0 auto 1.5rem auto;
    padding: 0.9rem 1.1rem 0.4rem 1.1rem; }
.st-key-home_hero textarea {
    background: transparent !important;
    border: none !important;
    box-shadow: none !important;
    font-size: 1.05rem; color: #1F1E1C;
    resize: none; }
.st-key-home_hero [data-testid="stFormSubmitButton"] {
    display: flex; justify-content: flex-end; }
.st-key-home_hero [data-testid="stFormSubmitButton"] button {
    background: #D97757 !important;
    border: none !important;
    color: #ffffff !important;
    border-radius: 999px;
    font-weight: 600;
    padding: 0.35rem 1.2rem; }
</style>
"""

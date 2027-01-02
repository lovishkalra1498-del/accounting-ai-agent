"""v98 - Claude-style shell for Mira (layout, theme, sidebar).

What this module is
-------------------
The layout shell Lovish approved from his own claude.ai
screenshot, corrected after the v97 round failed his live
review on Jan 1, 2027. It paints the shell (warm off-white
theme, left sidebar, home greeting) and renders the
sidebar; page routing still runs through app.py's
session_state["_page"] and the _nav_go callback, exactly
as since v3.3. Every page, the login gate
(src/auth_gate.py), the Neon stores and the Mira panel /
Call Mira machinery in app.py are untouched by this
module.

Why v97 failed, and what v98 does differently
---------------------------------------------
The live v97 sidebar rendered DARK BROWN with black text.
Root cause (full diagnosis in the v98 NOTES): the visible
sidebar surface is the INNER wrapper
[data-testid="stSidebarContent"], and five legacy CSS
blocks at the end of app.py painted it - v3.2 #101014,
v80's navy gradient, v89's dark-brown gradient
(#2B2320 -> #4A2413), plus white-text / coloured-pill
rules for the nav buttons (v3.1, v3.3). v97's SHELL_CSS
only recoloured the OUTER section element and never
targeted stSidebarContent, so the dark paint survived
while the shell's near-black text rules won - black on
dark brown. v98 attacks the root cause from both sides:
the legacy blocks in app.py have had their sidebar rules
REMOVED (they keep their main-area styling), and this
SHELL_CSS now paints every layer of the sidebar
(section, stSidebarContent, stSidebarUserContent) with
the pale palette, at winning specificity, with
!important where the cascade needs it.

The measured target (Lovish's signed-in claude.ai,
Jan 1, 2027, viewport 1588x1080)
----------------------------------------------------------------
- Main background #FAF9F5; sidebar #F0EEE6 - only
  slightly darker, hairline divider; sidebar 288px.
- Sidebar rows LEFT-aligned, ~14-15px, 40-44px tall,
  monochrome glyph icons in the text colour. No
  coloured fills anywhere in the sidebar; the active
  row is a flat #E7E4DA tint, hover the same family.
  Section headings in sentence case at ~12px, medium
  grey. The only orange in the sidebar is the wordmark
  asterisk and the user avatar - the same two accents
  Claude itself has.
- Home: serif greeting (~38px) centred around 38% of
  the viewport height; the ask box ~870px wide, white,
  radius 18px, soft shadow, with the + / mic / Ask Mira
  row inside its card; suggestion chips ~110px below.
- Conversation (started from the home box): messages
  in a ~740px centred column (user = right-aligned
  grey bubble, Mira = plain text), input docked at the
  bottom via st.chat_input (~1000px). The Mira
  chat view NEVER opens from the home box or the
  docked input; it opens only from the sidebar
  "Mira." entry (since v100 it opens full-screen
  over the main area, not as the old right panel).
- "New" returns to the greeting home and clears the
  conversation; the sidebar Dashboard entry (and
  "Your library") land on the Dashboard BOARD face
  (session_state["dash_view"] = "board") where the
  tools / demo / overview live.

Option A (from v97, kept): the shell sidebar hosts the
v96 saved-chats system - RECENTS renders
chat_sidebar.recent_chat_buttons() (the Neon-backed
saved-chats list, same keys and open behaviour as the
old menu), and the user area ends with
chat_sidebar.saved_data_controls() (the "My saved
data" expander). One change from v97: "New" is no
longer chat_sidebar._new_chat (which opened the
panel); it is the shell's own _on_new - the same
_clear() (mira_chat_id, partial-save and attachment
state, panel messages) plus panel closed, home_chat
cleared, dash_view "home", page Dashboard.

Hard rules honoured here
------------------------
- Exactly ONE button with key="mira_logout" exists in
  the whole app, and it lives in the user chip below.
- Nothing in this module emits elements into the main
  area before Part 10 of app.py (the v69 element-count
  rule that keeps the Call Mira card mounted). The
  greeting/hero are rendered by app.py's Dashboard
  branch, after Part 10.
- The theme CSS (SHELL_CSS) is emitted by app.py as
  the very last element of the run.
"""

import datetime as _datetime
import html as _html

import streamlit as st

from src import chat_sidebar as _chats

# --- design tokens (measured from claude.ai) ------------
BG = "#FAF9F5"
SIDEBAR_BG = "#F0EEE6"
CARD = "#FFFFFF"
BORDER = "#E3E0D5"
ACCENT = "#D97757"
INK = "#1F1E1C"
MUTED = "#7C786D"
SERIF = "Georgia, 'Times New Roman', Times, serif"

# The seven module entries of the Modules section:
# (sidebar label, existing page name in
# session_state["_page"], the nav key that page has
# used since v3.3). "Fraud Review" is the label Lovish
# approved; the page itself is still called
# "Fraud Arena" inside the app - only the sidebar
# label changes. The leading glyphs are plain text
# characters, so they inherit the row's text colour -
# monochrome, like Claude's line icons (Streamlit
# buttons cannot embed separate icon elements).
MODULES = [
    ("⌂ Dashboard", "Dashboard", "nav_btn_dashboard"),
    ("▦ Month-End Close", "Month-End Close", "nav_btn_close"),
    ("≣ Bank Reconciliation", "Bank Reconciliation",
     "nav_btn_bank"),
    ("▭ Credit Card Reconciliation", "Credit Card Reconciliation",
     "nav_btn_card"),
    ("✓ AP Review", "AP Review", "nav_btn_apreview"),
    ("⚑ Fraud Review", "Fraud Arena", "nav_btn_arena"),
    ("▣ Client Portal", "Client Portal", "nav_btn_portal"),
]

# Everything else the old sidebar listed, under
# "More" - same labels, same page names, same keys as
# _NAV_PAGES in app.py.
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

# Page name -> sidebar label, for Pinned / Recents rows.
_PAGE_LABELS = {dest: label for label, dest, _k in
                MODULES + MORE_PAGES}
_PAGE_LABELS.update({
    "Client Portal": "▣ Client Portal",
    "Dashboard": "⌂ Dashboard",
})

# The "Commands Mira understands" text, unchanged from
# the pre-v97 sidebar expander.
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


# --- identity + greeting --------------------------------

def _now_local():
    """The app's home timezone is Lovish's (US
    Eastern); Streamlit Cloud servers run on UTC,
    which would put the greeting hours off. Falls
    back to naive local time if zoneinfo is
    unavailable."""
    try:
        from zoneinfo import ZoneInfo

        return _datetime.datetime.now(ZoneInfo("America/New_York"))
    except Exception:
        return _datetime.datetime.now()


def user_identity():
    """(display name, first name, signed-in?) for the
    greeting and the user chip. Reads st.user the
    same guarded way src/auth_gate.py does; never
    raises. Fallbacks keep the demo door (no auth
    configured, Lovish testing) personal: name ->
    email prefix -> "Lovish Kalra"."""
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
    """The big serif greeting of the home view. Pure
    presentation - one markdown element, emitted by
    app.py's Dashboard branch."""
    _display, first, _signed_in = user_identity()
    st.markdown(
        '<div class="mira-greeting">'
        + _asterisk(34)
        + "<span>" + _html.escape(greeting_text(first))
        + "</span></div>",
        unsafe_allow_html=True,
    )


# --- sidebar ----------------------------------------------

def _open_mira():
    """The "Mira." entry: open the assistant chat -
    the app's existing talk-to-Mira surface (chat +
    Call Mira), rendered by Part 10 of app.py. Since
    v100 it opens as a FULL-SCREEN view over the main
    area (Lovish, Jan 1 2027 evening: "not like just
    on the right - it will show the entire screen");
    in v98/v99 the same surface was the right-side
    panel. The state is the same panel_open flag -
    only the container's CSS geometry changed. This
    is the ONLY sidebar route to it; the home box and
    the conversation input never open it."""
    st.session_state["panel_open"] = True


def _to_board():
    """Land on the Dashboard BOARD face (tools, demo,
    overview) rather than the greeting home."""
    st.session_state["dash_view"] = "board"


def _toggle(key):
    def _cb():
        st.session_state[key] = not st.session_state.get(key, False)

    return _cb


def _tracked_go(go, page, hook=None):
    """Wrap app.py's _nav_go so Pinned / Recents can
    be built from real navigation: the destination
    is recorded most-recent-first (max 4) in
    session_state["shell_recents"]. The optional
    hook runs first (the Dashboard board-face
    switch)."""

    def _cb():
        if hook is not None:
            hook()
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
                primary_never=False, hook=None):
    st.button(
        label,
        key=key,
        type=("primary"
              if (not primary_never and current_page == dest)
              else "secondary"),
        on_click=_tracked_go(go, dest, hook),
        width="stretch",
    )


def render_sidebar(*, current_page, go, cmd_handle):
    """Render the whole v98 sidebar. Call inside
    `with st.sidebar:` from app.py, in the same slot
    the pre-v97 sidebar block occupied (above
    Part 10).

    - go: app.py's _nav_go (sets
      session_state["_page"]).
    - cmd_handle: app.py's _cmd_handle, the on_change
      of the Command Mira input, so Search keeps the
      exact v83/v86 command behaviour.
    - The saved-chats system stays chat_sidebar's:
      the Recents chat list and the saved-data
      controls are its renderers (Option A). "New"
      uses its _clear() - see _on_new below.
    """
    display, _first, signed_in = user_identity()

    def _on_new():
        """v98 "New": a genuinely new conversation on
        the greeting home. chat_sidebar._clear()
        does the v97 Option A clearing (mira_chat_id,
        the partial-save and attachment state, the
        panel messages); on top of that the panel
        CLOSES (v97's _new_chat opened it - the home
        conversation replaces that behaviour), the
        home conversation flag clears, and the app
        lands on the home face of the Dashboard."""
        _chats._clear()
        st.session_state["panel_open"] = False
        st.session_state["home_chat"] = False
        st.session_state["dash_view"] = "home"
        go("Dashboard")

    # Wordmark: orange asterisk + serif "Mira" - the
    # one accent Claude's own sidebar carries too.
    st.markdown(
        '<div class="mira-wordmark">' + _asterisk(22)
        + "<span>Mira</span></div>",
        unsafe_allow_html=True,
    )
    st.caption("AI drafts — you review and decide.")

    # --- top group: New / Mira. / Search / Projects /
    # Your library / More (Lovish's order, from his
    # claude.ai sidebar). ---
    st.button("+ New", key="nav_btn_newchat",
              on_click=_on_new,
              width="stretch")
    # "Mira." - the talk-to-Mira entry. The label is
    # exactly "Mira." (Lovish, Jan 1 2027 - chosen
    # over "Mira Bot"). In v98 it wears the same plain
    # row styling as every other entry - no accent
    # fill, no accent text.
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
    # checklist and documents) and the Dashboard board
    # (the tools and the workspace file).
    _nav_button("▤ Projects", "Client Portal", "nav_projects",
                current_page, go, primary_never=True)
    _nav_button("▦ Your library", "Dashboard", "nav_library",
                current_page, go, primary_never=True,
                hook=_to_board)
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

    # --- Modules: the seven working pages, always
    # visible, wired to the real pages. ---
    _section("Modules")
    for _label, _dest, _key in MODULES:
        _nav_button(_label, _dest, _key, current_page, go,
                    hook=(_to_board if _dest == "Dashboard"
                          else None))

    # --- Pinned + Recents. Pinned holds pages the
    # user pinned from the page-recents below.
    # Recents leads with the real saved chats - the
    # Neon-backed list from chat_sidebar (Option A),
    # with the same keys and open behaviour the v96
    # menu had - and follows with the last pages
    # opened, each pinnable. ---
    _section("Pinned")
    _pins = list(st.session_state.get("shell_pinned") or [])
    if _pins:
        for _dest in _pins:
            _l, _r = st.columns([5, 1])
            with _l:
                st.button(
                    _PAGE_LABELS.get(_dest, _dest),
                    key="shell_pinned_" + _slug(_dest),
                    on_click=_tracked_go(
                        go, _dest,
                        _to_board if _dest == "Dashboard"
                        else None),
                    width="stretch")
            with _r:
                st.button(
                    "✕", key="shell_unpin_" + _slug(_dest),
                    on_click=_pin_toggle(_dest),
                    help="Unpin", width="stretch")
    else:
        st.caption("Nothing pinned yet — pin a recent "
                   "page to keep it here.")
    _section("Recents")
    _n_chats = _chats.recent_chat_buttons()
    _recents = list(st.session_state.get("shell_recents") or [])
    if _recents:
        for _dest in _recents:
            _l, _r = st.columns([5, 1])
            with _l:
                st.button(
                    _PAGE_LABELS.get(_dest, _dest),
                    key="shell_recent_" + _slug(_dest),
                    on_click=_tracked_go(
                        go, _dest,
                        _to_board if _dest == "Dashboard"
                        else None),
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


# --- theme ------------------------------------------------

SHELL_CSS = """
<style>
/* v98 shell theme - measured from Lovish's claude.ai
   (Jan 1, 2027, 1588x1080). Emitted by app.py as the
   LAST element of the run. The legacy end-of-file
   blocks in app.py no longer contain ANY sidebar
   rules (v98 removed them - they were the root cause
   of the dark-brown v97 sidebar), so these rules own
   the sidebar outright; specificity + !important are
   still used where Streamlit's own Emotion styles or
   the surviving global button rules compete. */

/* Hide Streamlit's own chrome; the header stays only
   as a transparent strip so the sidebar collapse
   control keeps working. */
[data-testid="stToolbar"], [data-testid="stDecoration"],
[data-testid="stStatusWidget"], #MainMenu, footer {
    display: none !important; }
header[data-testid="stHeader"] {
    background: rgba(0, 0, 0, 0); }

.stApp, [data-testid="stAppViewContainer"] {
    background: #FAF9F5 !important; }

/* Main column: 1300px cap (= the measured main area
   at a 1588px viewport with a 288px sidebar), and a
   modest top padding - the pre-v98 cascade left
   ~200px of dead space above module pages. The first
   selector ties the v67 wide rule's specificity and
   this block is emitted after it. */
[data-testid="stMain"] .block-container,
[data-testid="stMainBlockContainer"] {
    max-width: 1300px !important;
    padding-top: 1.75rem !important; }

/* === Sidebar: pale warm beige-grey on EVERY layer.
   The visible surface is the inner
   stSidebarContent wrapper - the element the legacy
   blocks painted dark - so it is painted here
   explicitly, gradient-free, along with the section
   and the user-content wrapper. */
section[data-testid="stSidebar"] {
    width: 288px !important;
    min-width: 288px !important;
    max-width: 288px !important;
    background: #F0EEE6 !important;
    border-right: 1px solid #E3E0D5; }
[data-testid="stSidebar"] [data-testid="stSidebarContent"] {
    background: #F0EEE6 !important;
    background-image: none !important;
    border-radius: 0 !important;
    margin: 0 !important;
    box-shadow: none !important;
    height: 100% !important; }
[data-testid="stSidebar"] [data-testid="stSidebarUserContent"] {
    background: transparent !important;
    padding: 1.1rem 0.9rem 1rem 0.9rem !important; }
[data-testid="stSidebar"] h1, [data-testid="stSidebar"] h2,
[data-testid="stSidebar"] h3, [data-testid="stSidebar"] p,
[data-testid="stSidebar"] label {
    color: #1F1E1C !important; }
[data-testid="stSidebar"] [data-testid="stCaptionContainer"],
[data-testid="stSidebar"] [data-testid="stCaptionContainer"] * {
    color: #7C786D !important; }
[data-testid="stSidebar"] hr {
    border-color: #E3E0D5; }

/* Sidebar rows: flat, LEFT-aligned, ~14.7px, at
   least 40px tall, monochrome (glyphs inherit the
   text colour). Hover and the current page (a
   type="primary" button) are flat light-grey tints
   from the same family - no colour, no shadow, no
   gradient, anywhere. */
[data-testid="stSidebar"] .stButton > button {
    background: transparent !important;
    background-image: none !important;
    border: none !important;
    box-shadow: none !important;
    color: #1F1E1C !important;
    font-size: 0.92rem;
    font-weight: 500;
    justify-content: flex-start !important;
    text-align: left !important;
    border-radius: 8px;
    padding: 0.5rem 0.6rem;
    min-height: 40px;
    width: 100%; }
[data-testid="stSidebar"] .stButton > button p,
[data-testid="stSidebar"] .stButton > button div {
    text-align: left !important;
    justify-content: flex-start !important; }
[data-testid="stSidebar"] .stButton > button:hover {
    background: #EAE7DD !important;
    color: #1F1E1C !important; }
[data-testid="stSidebar"] .stButton > button:active,
[data-testid="stSidebar"] .stButton > button:focus {
    background: #EAE7DD !important;
    color: #1F1E1C !important;
    box-shadow: none !important; }
[data-testid="stSidebar"] .stButton > button[kind="primary"],
[data-testid="stSidebar"] .stButton
    > button[data-testid="stBaseButton-primary"] {
    background: #E7E4DA !important;
    background-image: none !important;
    color: #1F1E1C !important;
    font-weight: 600;
    box-shadow: none !important; }
[data-testid="stSidebar"] .stButton > button[kind="primary"] p,
[data-testid="stSidebar"] .stButton
    > button[data-testid="stBaseButton-primary"] p {
    color: #1F1E1C !important;
    font-weight: 600; }
/* Pin / unpin mini-buttons sit in a narrow column. */
[data-testid="stSidebar"] [class*="st-key-shell_pin"] button,
[data-testid="stSidebar"] [class*="st-key-shell_unpin"] button {
    padding-left: 0.1rem; padding-right: 0.1rem;
    justify-content: center !important; }

/* Sidebar inputs + expanders on the pale ground. */
[data-testid="stSidebar"] [data-testid="stTextInput"] input {
    background: #FFFFFF !important;
    border: 1px solid #E3E0D5;
    border-radius: 10px;
    color: #1F1E1C !important; }
[data-testid="stSidebar"] [data-testid="stExpander"] {
    background: transparent;
    border: 1px solid #E3E0D5;
    border-radius: 10px; }

.mira-wordmark {
    display: flex; align-items: center; gap: 0.5rem;
    font-family: Georgia, 'Times New Roman', Times, serif;
    font-size: 1.55rem; font-weight: 700; color: #1F1E1C;
    margin: 0 0 0.1rem 0; }
.mira-side-section {
    font-size: 0.75rem; font-weight: 600;
    letter-spacing: 0.01em; color: #7C786D;
    margin: 1.1rem 0 0.3rem 0; }
.mira-user-chip {
    display: flex; align-items: center; gap: 0.6rem;
    margin-top: 0.9rem; padding-top: 0.8rem;
    border-top: 1px solid #E3E0D5; }
.mira-user-avatar {
    background: #D97757; color: #ffffff;
    border-radius: 999px; width: 38px; height: 38px;
    flex: 0 0 38px; display: flex; align-items: center;
    justify-content: center; font-weight: 700; }
.mira-user-name {
    color: #1F1E1C; font-weight: 600; line-height: 1.2; }
.mira-user-sub {
    color: #7C786D; font-size: 0.8rem; line-height: 1.2; }

/* Quiet serif page title where the v3.2 gradient
   banner used to be (hidden on the Dashboard page -
   the home greeting / board do the talking there). */
.mira-page-title {
    font-family: Georgia, 'Times New Roman', Times, serif;
    font-size: 1.3rem; color: #1F1E1C;
    margin: 0.1rem 0 0.7rem 0; }
.mira-page-title-home { display: none; }

/* === Home: greeting + the big ask box. The greeting
   block is centred around ~38% of the viewport
   height via a viewport-relative top margin (the
   greeting renders only on the home face). */
.mira-greeting {
    display: flex; align-items: center;
    justify-content: center; gap: 0.7rem;
    font-family: Georgia, 'Times New Roman', Times, serif;
    font-size: 2.4rem; font-weight: 500; color: #1F1E1C;
    text-align: center; margin: 30vh 0 1.4rem 0; }
.st-key-home_hero {
    background: #FFFFFF;
    border: 1px solid #E6E2D6;
    border-radius: 18px;
    box-shadow: 0 10px 30px rgba(80, 55, 20, 0.06);
    max-width: 870px;
    margin: 0 auto;
    padding: 0.7rem 1rem 0.55rem 1rem; }
.st-key-home_hero textarea {
    background: transparent !important;
    border: none !important;
    box-shadow: none !important;
    font-size: 1.02rem; color: #1F1E1C;
    resize: none; }
/* The + / mic presses in the box's bottom row are
   quiet ghost buttons; the send is Claude's round
   up-arrow button at the row's right end (accent
   fill, white arrow) - v100, previously a wide
   "Ask Mira" pill. */
.st-key-home_hero .st-key-hero_plus button,
.st-key-home_hero .st-key-hero_mic button {
    background: transparent !important;
    background-image: none !important;
    border: none !important;
    box-shadow: none !important;
    color: #57534A !important;
    font-size: 1.1rem;
    padding: 0.25rem 0.4rem; }
.st-key-home_hero .st-key-hero_send {
    display: flex; justify-content: flex-end; }
.st-key-home_hero .st-key-hero_send button {
    background: #D97757 !important;
    background-image: none !important;
    border: none !important;
    box-shadow: none !important;
    color: #ffffff !important;
    border-radius: 50%;
    width: 38px; height: 38px; min-height: 38px;
    padding: 0;
    font-size: 1.05rem; font-weight: 600;
    line-height: 1; }
.mira-boxrow {
    display: flex; justify-content: space-between;
    max-width: 870px; margin: 0.55rem auto 0 auto;
    padding: 0 0.4rem;
    color: #8A8578; font-size: 0.85rem; }
/* Suggestion chips, ~110px below the box row (the
   measured gap to Claude's Recent artifacts row). */
.st-key-home_chips {
    max-width: 870px;
    margin: 104px auto 0 auto; }
.st-key-home_chips .stButton > button {
    background: #FFFFFF !important;
    background-image: none !important;
    border: 1px solid #E0DCCF !important;
    box-shadow: none !important;
    color: #3E3B34 !important;
    border-radius: 999px;
    font-weight: 500;
    padding: 0.45rem 0.8rem; }
.st-key-home_chips .stButton > button:hover {
    background: #F0EEE6 !important;
    color: #1F1E1C !important; }

/* === Conversation in the main area: one centred
   column; user turns are right-aligned light-grey
   bubbles; Mira's replies render as plain markdown
   (no bubble, no avatar). */
.st-key-home_convo {
    max-width: 740px;
    margin: 0 auto;
    width: 100%;
    padding-top: 0.5rem; }
.st-key-home_convo [data-testid="stMarkdownContainer"] p {
    line-height: 1.6; }
.mira-urow {
    display: flex; justify-content: flex-end;
    margin: 0.9rem 0; }
.mira-ububble {
    background: #ECE9E1; color: #1F1E1C;
    border-radius: 18px;
    padding: 0.55rem 1rem;
    max-width: 78%;
    line-height: 1.5;
    overflow-wrap: anywhere; }
.mira-ububble p { margin: 0; }

/* The docked conversation input (st.chat_input
   renders in the bottom bar): centred ~1000px,
   white, radius 16px, soft shadow - Claude's
   conversation composer. */
[data-testid="stBottom"] {
    background: #FAF9F5 !important; }
[data-testid="stBottom"] .block-container,
[data-testid="stBottomBlockContainer"] {
    max-width: 1020px !important;
    margin: 0 auto !important;
    padding-top: 0.4rem !important;
    padding-bottom: 1.1rem !important; }
[data-testid="stChatInput"] {
    background: #FFFFFF;
    border: 1px solid #E0DCCF;
    border-radius: 16px;
    box-shadow: 0 8px 24px rgba(80, 55, 20, 0.06);
    padding: 0.3rem 0.45rem; }
[data-testid="stChatInput"] textarea {
    font-size: 1rem; color: #1F1E1C; }
</style>
"""

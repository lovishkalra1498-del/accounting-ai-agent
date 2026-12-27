"""v94 - Social login for Mira (Google / Microsoft), visible front door.

Uses Streamlit's built-in OIDC auth (st.login / st.user / st.logout,
Streamlit >= 1.42; the app pins streamlit==1.67.0).

Behaviour contract
------------------
- Auth counts as CONFIGURED only when Streamlit Secrets hold a
  complete [auth] block: redirect_uri, cookie_secret, and at least
  one provider ([auth.google] / [auth.microsoft]) carrying both a
  client_id and a client_secret. The exact secrets format lives in
  the v93 staging README (kept out of the app on purpose).
- Configured + not signed in: a themed login screen renders and the
  rest of the app does not run (st.stop()). Configured providers get
  real buttons that call st.login(name). A provider that is not
  configured yet shows as a DISABLED button with the setup note, so
  a half-finished setup never calls st.login for a missing provider
  (that would raise).
- Configured + signed in: the sidebar shows who is signed in, with a
  Log out button; the app then runs normally.
- NOT configured (no secrets file, no [auth] block, or a block
  missing redirect_uri / cookie_secret / every provider): since v94
  the front door is VISIBLE instead of a silent no-op - the same
  themed login screen renders with both provider buttons DISABLED,
  the setup note, and a working "Enter Mira - demo, no sign-in yet"
  button. Clicking it sets st.session_state["mira_demo_entry"] and
  reruns; the gate then lets that session into the app exactly as
  before v93. Nobody is ever locked out by a missing setup.
- The demo-entry flag is honoured ONLY in the not-configured case.
  The moment any provider is configured the flag is ignored, so a
  signed-out visitor must use the real login - the demo door can
  never bypass a configured gate.
- Detecting the configuration must never raise - every secrets
  access below is wrapped, because touching st.secrets with no
  secrets file raises StreamlitSecretNotFoundError.

Apple sign-in is deliberately not wired up: it needs a paid Apple
Developer account and does not fit Streamlit's built-in OIDC flow.
The login screen says so honestly ("Apple sign-in coming soon")
instead of showing a button that cannot work.
"""

import os

import streamlit as st

_PROVIDERS = (
    ("google", "Continue with Google"),
    ("microsoft", "Continue with Microsoft"),
)

_DEMO_ENTRY_KEY = "mira_demo_entry"
_DEMO_ENTRY_LABEL = "Enter Mira — demo, no sign-in yet"
_SETUP_NOTE = (
    "Sign-in is being set up — the owner is connecting "
    "Google and Microsoft."
)

_LOGIN_CSS = """
<style>
/* v94 login screen - Mira cream/terracotta (matches the v89 theme
   that app.py paints in-app; config.toml still holds the old v80
   palette, so the login screen carries its own colours). */
.stApp { background-color: #F5F1E8; }
div[data-testid="stVerticalBlockBorderWrapper"] {
    background: #FFFFFF;
    border: 1px solid #E7DFCE;
    border-radius: 18px;
    box-shadow: 0 10px 30px rgba(80, 55, 20, 0.08);
    padding: 0.6rem 0.4rem;
}
.mira-login-card { text-align: center; }
.mira-login-card h1 {
    color: #3B2A1A; font-size: 1.7rem; margin: 0.4rem 0 0.2rem 0;
}
.mira-login-card p.tagline { color: #8A7A5F; margin: 0 0 0.4rem 0; }
.mira-login-card p.setup-note {
    color: #8A7A5F; font-size: 0.9rem; margin-top: 0.9rem;
}
.mira-login-card p.apple-note {
    color: #A08E6D; font-size: 0.85rem; margin-top: 1.1rem;
}
div[data-testid="stButton"] > button {
    border-radius: 999px; font-weight: 600;
}
</style>
"""


def _auth_section():
    """Return the [auth] secrets mapping, or None. Never raises."""
    try:
        if "auth" not in st.secrets:
            return None
        auth = st.secrets["auth"]
    except Exception:
        return None
    try:
        # Secrets values come back as AttrDict / dict-like mappings.
        return dict(auth)
    except Exception:
        return None


def _configured_providers():
    """Names of the providers that are fully configured, in display
    order. Empty list = auth not set up. A partial secrets block
    (missing redirect_uri / cookie_secret / a provider secret) also
    counts as not set up, so a half-finished setup can never break
    or lock the live app."""
    auth = _auth_section()
    if not auth:
        return []
    if not auth.get("redirect_uri") or not auth.get("cookie_secret"):
        return []
    ready = []
    for name, _label in _PROVIDERS:
        block = auth.get(name)
        if not isinstance(block, dict):
            try:
                block = dict(block) if block else None
            except Exception:
                block = None
        if block and block.get("client_id") and block.get("client_secret"):
            ready.append(name)
    return ready


def _is_logged_in():
    try:
        return bool(st.user.is_logged_in)
    except Exception:
        return False


def _user_field(field):
    try:
        value = getattr(st.user, field, None)
    except Exception:
        return None
    return value or None


def _demo_entered():
    try:
        return bool(st.session_state.get(_DEMO_ENTRY_KEY))
    except Exception:
        return False


def _login_screen(providers):
    """Render the themed login screen, then st.stop().

    `providers` lists the fully configured providers: those get real
    buttons wired to st.login(); every other provider renders as a
    disabled button (st.login is never called for it - it would
    raise). When at least one provider is missing, the setup note
    shows. When NO provider is configured, a demo-entry button lets
    the visitor into the app for this session instead of locking
    them out.
    """
    st.markdown(_LOGIN_CSS, unsafe_allow_html=True)
    _left, mid, _right = st.columns([1, 2, 1])
    with mid:
        with st.container(border=True):
            avatar = os.path.join(
                os.path.dirname(os.path.abspath(__file__)),
                "mira_avatar.png",
            )
            if os.path.exists(avatar):
                _a, centre, _b = st.columns([2, 1, 2])
                with centre:
                    st.image(avatar, width="stretch")
            st.markdown(
                '<div class="mira-login-card">'
                "<h1>Welcome to Mira</h1>"
                '<p class="tagline">AI drafts, the accountant decides.'
                " Sign in to open your workspace.</p></div>",
                unsafe_allow_html=True,
            )
            for name, label in _PROVIDERS:
                if name in providers:
                    if st.button(
                        label, key=f"mira_login_{name}",
                        width="stretch",
                    ):
                        st.login(name)
                else:
                    st.button(
                        label, key=f"mira_login_{name}",
                        width="stretch", disabled=True,
                    )
            if len(providers) < len(_PROVIDERS):
                st.markdown(
                    '<div class="mira-login-card">'
                    f'<p class="setup-note">{_SETUP_NOTE}</p>'
                    "</div>",
                    unsafe_allow_html=True,
                )
            if not providers:
                if st.button(
                    _DEMO_ENTRY_LABEL, key="mira_demo_entry_btn",
                    width="stretch",
                ):
                    st.session_state[_DEMO_ENTRY_KEY] = True
                    st.rerun()
            st.markdown(
                '<div class="mira-login-card">'
                '<p class="apple-note">Apple sign-in coming soon.</p>'
                "</div>",
                unsafe_allow_html=True,
            )
    st.stop()


def _sidebar_identity():
    with st.sidebar:
        name = _user_field("name")
        email = _user_field("email")
        who = name or email or "Signed in"
        st.markdown(f"**{who}**")
        if email and name:
            st.caption(email)
        if st.button("Log out", key="mira_logout",
                     width="stretch"):
            st.logout()


def enforce_login():
    """Call once, immediately after st.set_page_config in app.py."""
    providers = _configured_providers()
    if providers:
        # Real mode (v93 behaviour). The demo-entry flag is ignored
        # here on purpose: once a real login exists, a signed-out
        # visitor must use it.
        if not _is_logged_in():
            _login_screen(providers)
        _sidebar_identity()
        return
    # Nothing configured yet: show the visible front door, but never
    # lock anyone out - the demo-entry button (or the session flag
    # it sets) lets the app run exactly as it did before v93.
    if _demo_entered():
        return
    _login_screen(providers)

"""v93 - Optional social login for Mira (Google / Microsoft).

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
  rest of the app does not run (st.stop()).
- Configured + signed in: the sidebar shows who is signed in, with a
  Log out button; the app then runs normally.
- NOT configured (no secrets file, no [auth] block, or a partial
  block): this module is a complete no-op and the app runs exactly
  as it did before v93. Detecting the configuration must never
  raise - every secrets access below is wrapped, because touching
  st.secrets with no secrets file raises
  StreamlitSecretNotFoundError.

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

_LOGIN_CSS = """
<style>
/* v93 login screen - Mira cream/terracotta (matches the v89 theme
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
    order. Empty list = auth not set up = gate stays off. A partial
    secrets block (missing redirect_uri / cookie_secret / a provider
    secret) also counts as not set up, so a half-finished setup can
    never break or lock the live app."""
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


def _login_screen(providers):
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
            labels = dict(_PROVIDERS)
            for name in providers:
                if st.button(
                    labels[name], key=f"mira_login_{name}",
                    width="stretch",
                ):
                    st.login(name)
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
    if not providers:
        return
    if not _is_logged_in():
        _login_screen(providers)
    _sidebar_identity()

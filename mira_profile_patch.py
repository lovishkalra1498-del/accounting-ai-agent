"""mira_profile_patch.py - v49: Mira's big centered profile header.

Why: in the assistant panel, Mira's avatar renders small
(44px) in the top-left corner, next to her name - more like
a toolbar icon than a person. Lovish wants the profile-card
look (like Muse's own profile header): a BIG round avatar
centered at the top of the panel, her name centered beneath
it, and the status line centered beneath that.

What changes (src/app.py only, one anchored block - the
panel header):
- The close (X) button keeps its top-right spot, key and
  behaviour; it just gets its own slim row first.
- The header then renders ONE centered markdown block:
  the avatar at 120px, circular (border-radius 50%), with
  a soft mint/teal ring; "Mira" centered and bold beneath;
  the unchanged status text "Your AI assistant - ready
  to help" (with its green dot) centered beneath that.
- The v46 speaking behaviour is preserved: while a spoken
  reply is pending (session_state["mira_say"] set), the
  avatar in the centered block carries the same miraPulse
  ring animation, with the pulse count derived from the
  reply length exactly as v46 did.
- If the avatar file is missing (or cannot be read), the
  block degrades gracefully to centered name + status
  only - no broken image, no error.

Nothing else changes: the divider, the "Mira speaks her
replies" toggle, the Call Mira button, the local-call-mode
checkbox, the greeting, chat messages and the voice input
all stay exactly as they are, and the call card (which
already shows a big centered avatar) is untouched.

Run from the project root:
    PYTHONPATH=. .venv/bin/python mira_profile_patch.py
Aborts, changing nothing, if the anchor is not found
exactly once or the patch is already applied.
"""
import sys

APP_PATH = "src/app.py"

OLD = r'''        _head_l, _head_r = st.columns([5, 1])
        with _head_l:
            _mira_saying = st.session_state.get("mira_say")
            if _MIRA_AVATAR and _mira_saying:
                try:
                    import base64 as _b64
                    _img64 = _b64.b64encode(
                        open(_MIRA_AVATAR, "rb").read()
                    ).decode()
                    _pulses = max(
                        2, int(len(_mira_saying) / 16) + 2)
                    st.markdown(
                        "<style>@keyframes miraPulse"
                        "{0%,100%{box-shadow:0 0 0 0 "
                        "rgba(20,184,166,.45)}50%{box-shadow:"
                        "0 0 0 12px rgba(20,184,166,0)}}"
                        "</style>"
                        "<img src='data:image/png;base64,"
                        + _img64 + "' style='width:44px;"
                        "border-radius:24%;animation:"
                        "miraPulse 1.2s ease-in-out "
                        + str(_pulses) + "'>",
                        unsafe_allow_html=True)
                except Exception:
                    st.image(_MIRA_AVATAR, width=44)
            elif _MIRA_AVATAR:
                st.image(_MIRA_AVATAR, width=44)
            st.markdown("**Mira**")
            st.caption("\U0001F7E2 Your AI assistant"
                       " - ready to help")
        with _head_r:
            if st.button("\u2715", key="panel_close_btn"):
                st.session_state["panel_open"] = False
                st.rerun()'''

NEW = r'''        _head_l, _head_r = st.columns([5, 1])
        with _head_r:
            if st.button("\u2715", key="panel_close_btn"):
                st.session_state["panel_open"] = False
                st.rerun()
        # v49: big centered profile header - large round
        # avatar in the middle of the panel, name and
        # status centered beneath it (profile-card look).
        # While a spoken reply is pending (mira_say set),
        # the avatar keeps the v46 pulsing-ring glow.
        _mira_saying = st.session_state.get("mira_say")
        _profile_img = ""
        if _MIRA_AVATAR:
            try:
                import base64 as _b64
                _img64 = _b64.b64encode(
                    open(_MIRA_AVATAR, "rb").read()
                ).decode()
                _img_style = (
                    "width:120px;height:120px;"
                    "object-fit:cover;border-radius:50%;"
                    "border:3px solid rgba(20,184,166,.55);"
                    "box-shadow:0 0 0 5px "
                    "rgba(20,184,166,.15);")
                if _mira_saying:
                    _pulses = max(
                        2, int(len(_mira_saying) / 16) + 2)
                    _profile_img = (
                        "<style>@keyframes miraPulse"
                        "{0%,100%{box-shadow:0 0 0 0 "
                        "rgba(20,184,166,.45)}50%{box-shadow:"
                        "0 0 0 12px rgba(20,184,166,0)}}"
                        "</style>"
                        "<img src='data:image/png;base64,"
                        + _img64 + "' style='" + _img_style
                        + "animation:miraPulse 1.2s "
                        "ease-in-out " + str(_pulses) + "'>")
                else:
                    _profile_img = (
                        "<img src='data:image/png;base64,"
                        + _img64 + "' style='" + _img_style
                        + "'>")
            except Exception:
                _profile_img = ""
        st.markdown(
            "<div style='text-align:center;"
            "padding:0.1rem 0 0.2rem'>"
            + _profile_img
            + "<div style='font-size:1.35rem;"
            "font-weight:700;margin-top:0.45rem'>"
            "Mira</div>"
            "<div style='color:#5b7a72;font-size:0.85rem;"
            "margin-top:0.1rem'>"
            "\U0001F7E2 Your AI assistant"
            " - ready to help</div></div>",
            unsafe_allow_html=True)'''


def _size(text):
    return len(text.encode("utf-8"))


def main():
    with open(APP_PATH, "r", encoding="utf-8") as f:
        app = f.read()
    before = _size(app)

    if "big centered profile header" in app:
        print("ABORT - app.py already has the v49 profile header")
        return 1
    if app.count(OLD) != 1:
        print("ABORT - app.py header anchor found " +
              str(app.count(OLD)) + " times (need 1)")
        return 1

    app = app.replace(OLD, NEW, 1)

    with open(APP_PATH, "w", encoding="utf-8") as f:
        f.write(app)
    print("PATCHED OK - app.py %d -> %d bytes"
          % (before, _size(app)))
    return 0


if __name__ == "__main__":
    sys.exit(main())

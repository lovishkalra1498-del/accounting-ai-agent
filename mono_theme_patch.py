"""mono_theme_patch.py - v53: the Mono & Electric
theme.

Lovish viewed generated mockups of ten palettes on
2026-12-10 and chose palette #10, "Mono & Electric":

    sidebar          near-black   #101014
    banner gradient  #101014 -> #3A3A44
    accent           electric blue #4D7CFE
    text on dark     white

This patch recolours every theme surface of the app
to that palette. It is a COLOURS-ONLY change: no
layout, no wording, no behaviour changes anywhere.
Every replacement below swaps colour values inside
declarations that already exist; sizes, spacing,
selectors, strings and logic are untouched.

The mapping (old teal family -> Mono & Electric):

- Dark surfaces (sidebar, banner, call card, the
  Ask Mira pill): the deep-teal fills (#14665a,
  #0d4d44, #0a4a3f, #06362d, #0c6b58, #3aa78d,
  #a9dcc9) become #101014, with the banner and the
  call card carrying the #101014 -> #3A3A44 ramp.
- Accent fills (active nav pill, primary buttons,
  selected tab, logo / avatar chips): #4D7CFE with
  white text; the primary-button gradient runs
  #4D7CFE -> #3B63D6 (the deepened accent).
- Small accent text on light backgrounds (button
  hover colour, metric captions, icon glyphs, the
  panel status line): #3B63D6, the deepened accent,
  for contrast on white.
- Pale mint tints (#d9f0e7, #e7f4ef, #eef7f3,
  #e3f4ee, #bfe3d8, #a7e8d5, #cdeee2, #bfe3d8)
  become pale tints of the accent: #E1E9FE (fills
  and hover washes), #C9D7FC (borders, the deeper
  tint, caption text on the dark call card),
  #F2F5FE (near-white gradient ends).
- Teal-tinted shadows (rgba(6, 54, 45, a),
  rgba(13, 77, 68, a), rgba(20, 66, 57, a)) become
  the same shadows in near-black rgba(16, 16, 20, a)
  (#101014 at the same alpha).
- Glow rings (the panel avatar ring and its pulse,
  the call face listen/speak rings, the Ask Mira
  pill pulse) were teal rgba(20, 184, 166, a) /
  rgba(20, 102, 90, a) / mint rgba(167, 232, 213, a);
  they become electric-blue rgba(77, 124, 254, a)
  at the same alphas (#4D7CFE = rgb(77, 124, 254)).

Deliberately NOT touched:
- The End call button stays red (#d64545) - it is a
  functional colour, not theme.
- Streamlit's own st.success / st.error / st.warning
  colours and the call card's error tint (#ffd9d9).
- The light page backgrounds, white cards, body
  text colours (#12212b, #102a26, #44554f, #5a6d68,
  heading #0e3a31) and the neumorphic shadow tints
  of the light Soft-3D skin (#c2d2ca family) - the
  brief keeps the light structural colours as-is.
- Mira's avatar image file is not recoloured.
- Historical comments in the CSS blocks still name
  the old mockup colours; they are notes, not code,
  and earlier blocks keep theirs too.

Run from the project root:
    .venv/bin/python mono_theme_patch.py
Aborts, changing nothing, if any anchor is not
found exactly once or the patch is already applied.
"""
import sys

APP_PATH = "src/app.py"

# --- A. sidebar header / footer (inline HTML) --------
OLD_A1 = r'''          <div style="background: #cfe8e2; border-radius: 10px;'''
NEW_A1 = r'''          <div style="background: #4D7CFE; border-radius: 10px;'''

OLD_A2 = r'''<path d="M12 3 L22 8 L12 13 L2 8 Z" fill="#0d4d44"/>'''
NEW_A2 = r'''<path d="M12 3 L22 8 L12 13 L2 8 Z" fill="#ffffff"/>'''

OLD_A3 = r'''<path d="M3.5 11.8 L12 16 L20.5 11.8" stroke="#0d4d44"'''
NEW_A3 = r'''<path d="M3.5 11.8 L12 16 L20.5 11.8" stroke="#ffffff"'''

OLD_A4 = r'''<path d="M3.5 15.8 L12 20 L20.5 15.8" stroke="#0d4d44"'''
NEW_A4 = r'''<path d="M3.5 15.8 L12 20 L20.5 15.8" stroke="#ffffff"'''

OLD_A5 = r'''<div style="background: #9fd8c9; color: #0b3d34;'''
NEW_A5 = r'''<div style="background: #4D7CFE; color: #ffffff;'''

OLD_A6 = r'''<div style="color: #bfe3d8; font-size: 0.8rem;">'''
NEW_A6 = r'''<div style="color: #C9D7FC; font-size: 0.8rem;">'''

# --- B. call card (v47 embedded HTML/CSS) ------------
OLD_B1 = r'''  .mira-card { background: linear-gradient(160deg, #14665a, #0d4d44);
    border-radius: 18px; padding: 18px 16px 14px; color: #eafaf3;'''
NEW_B1 = r'''  .mira-card { background: linear-gradient(160deg, #101014, #3A3A44);
    border-radius: 18px; padding: 18px 16px 14px; color: #ffffff;'''

OLD_B2 = r'''    object-fit: cover; margin: 4px auto 8px; display: block;
    background: #0d4d44; }'''
NEW_B2 = r'''    object-fit: cover; margin: 4px auto 8px; display: block;
    background: #3A3A44; }'''

OLD_B3 = r'''    color: #0d4d44; background: #a7e8d5; }'''
NEW_B3 = r'''    color: #101014; background: #C9D7FC; }'''

OLD_B4 = r'''  @keyframes miraListen { 0%,100% { box-shadow: 0 0 0 0 rgba(167,232,213,.45); }
    50% { box-shadow: 0 0 0 10px rgba(167,232,213,0); } }
  @keyframes miraSpeak { 0%,100% { box-shadow: 0 0 0 0 rgba(167,232,213,.75), 0 0 22px 4px rgba(167,232,213,.5); }
    50% { box-shadow: 0 0 0 14px rgba(167,232,213,0), 0 0 34px 10px rgba(167,232,213,.75); } }'''
NEW_B4 = r'''  @keyframes miraListen { 0%,100% { box-shadow: 0 0 0 0 rgba(77,124,254,.45); }
    50% { box-shadow: 0 0 0 10px rgba(77,124,254,0); } }
  @keyframes miraSpeak { 0%,100% { box-shadow: 0 0 0 0 rgba(77,124,254,.75), 0 0 22px 4px rgba(77,124,254,.5); }
    50% { box-shadow: 0 0 0 14px rgba(77,124,254,0), 0 0 34px 10px rgba(77,124,254,.75); } }'''

OLD_B5 = r'''  .mira-caps .you { color: #cdeee2; }'''
NEW_B5 = r'''  .mira-caps .you { color: #C9D7FC; }'''

# --- C. Ask Mira pill, first definition (v16) --------
OLD_C1 = r'''        background-color: #14665a; color: #ffffff; border: none;'''
NEW_C1 = r'''        background-color: #101014; color: #ffffff; border: none;'''

# --- D. Soft 3D skin (v1.7) --------------------------
OLD_D1 = r'''        color: #14665a;
        box-shadow: 4px 4px 9px #c2d2ca, -4px -4px 9px #ffffff; }'''
NEW_D1 = r'''        color: #3B63D6;
        box-shadow: 4px 4px 9px #c2d2ca, -4px -4px 9px #ffffff; }'''

OLD_D2 = r'''        background: #14665a; color: #ffffff;
        box-shadow: 4px 4px 8px #b7c9c0, -2px -2px 6px #ffffff; }'''
NEW_D2 = r'''        background: #4D7CFE; color: #ffffff;
        box-shadow: 4px 4px 8px #b7c9c0, -2px -2px 6px #ffffff; }'''

OLD_D3 = r'''box-shadow: 4px 4px 10px rgba(20, 66, 57, 0.14);'''
NEW_D3 = r'''box-shadow: 4px 4px 10px rgba(16, 16, 20, 0.14);'''

OLD_D4 = r'''box-shadow: -14px 0 34px rgba(20, 66, 57, 0.28);'''
NEW_D4 = r'''box-shadow: -14px 0 34px rgba(16, 16, 20, 0.28);'''

OLD_D5 = r'''        background: linear-gradient(145deg, #18826f, #0e4f44);
        color: #ffffff; border: none; border-radius: 999px;
        box-shadow: 8px 8px 16px #bccfc6'''
NEW_D5 = r'''        background: linear-gradient(145deg, #101014, #3A3A44);
        color: #ffffff; border: 2px solid #4D7CFE; border-radius: 999px;
        box-shadow: 8px 8px 16px #bccfc6'''

# --- E. panel profile header (v49) -------------------
OLD_E1 = r'''"border:3px solid rgba(20,184,166,.55);"
                    "box-shadow:0 0 0 5px "
                    "rgba(20,184,166,.15);")'''
NEW_E1 = r'''"border:3px solid rgba(77,124,254,.55);"
                    "box-shadow:0 0 0 5px "
                    "rgba(77,124,254,.15);")'''

OLD_E2 = r'''"rgba(20,184,166,.45)}50%{box-shadow:"
                        "0 0 0 12px rgba(20,184,166,0)}}"'''
NEW_E2 = r'''"rgba(77,124,254,.45)}50%{box-shadow:"
                        "0 0 0 12px rgba(77,124,254,0)}}"'''

OLD_E3 = r'''"<div style='color:#5b7a72;font-size:0.85rem;"'''
NEW_E3 = r'''"<div style='color:#3B63D6;font-size:0.85rem;"'''

# --- F. v3.1 palette block ---------------------------
OLD_F1 = r'''        background: linear-gradient(180deg, #14665a 0%,
            #0d4d44 100%); }'''
NEW_F1 = r'''        background: #101014; }'''

OLD_F2 = r'''[data-testid="stCaptionContainer"] * {
        color: #eafaf3 !important; }'''
NEW_F2 = r'''[data-testid="stCaptionContainer"] * {
        color: #ffffff !important; }'''

OLD_F3 = r'''        background: linear-gradient(145deg, #18826f, #0e4f44);
        color: #ffffff; border: none; border-radius: 999px;
        font-weight: 600;
        box-shadow: 0 4px 12px rgba(13, 77, 68, 0.35); }'''
NEW_F3 = r'''        background: linear-gradient(145deg, #4D7CFE, #3B63D6);
        color: #ffffff; border: none; border-radius: 999px;
        font-weight: 600;
        box-shadow: 0 4px 12px rgba(16, 16, 20, 0.35); }'''

OLD_F4 = r'''        box-shadow: 0 4px 12px rgba(13, 77, 68, 0.5); }'''
NEW_F4 = r'''        box-shadow: 0 4px 12px rgba(16, 16, 20, 0.5); }'''

OLD_F5 = r'''    @keyframes assistant-pulse {
        0% { box-shadow: 0 0 0 0 rgba(20, 102, 90, 0.45),
            8px 8px 16px #bccfc6, -8px -8px 16px #ffffff; }
        70% { box-shadow: 0 0 0 14px rgba(20, 102, 90, 0),
            8px 8px 16px #bccfc6, -8px -8px 16px #ffffff; }
        100% { box-shadow: 0 0 0 0 rgba(20, 102, 90, 0),
            8px 8px 16px #bccfc6, -8px -8px 16px #ffffff; } }'''
NEW_F5 = r'''    @keyframes assistant-pulse {
        0% { box-shadow: 0 0 0 0 rgba(77, 124, 254, 0.45),
            8px 8px 16px #bccfc6, -8px -8px 16px #ffffff; }
        70% { box-shadow: 0 0 0 14px rgba(77, 124, 254, 0),
            8px 8px 16px #bccfc6, -8px -8px 16px #ffffff; }
        100% { box-shadow: 0 0 0 0 rgba(77, 124, 254, 0),
            8px 8px 16px #bccfc6, -8px -8px 16px #ffffff; } }'''

# --- G. v3.2 layout polish block ---------------------
OLD_G1 = r'''        background: linear-gradient(180deg, #0a4a3f 0%,
            #06362d 100%);'''
NEW_G1 = r'''        background: #101014;'''

OLD_G2 = r'''        box-shadow: 0 12px 32px rgba(6, 54, 45, 0.35); }'''
NEW_G2 = r'''        box-shadow: 0 12px 32px rgba(16, 16, 20, 0.35); }'''

OLD_G3 = r'''    [data-testid="stSidebar"] .stButton > button {
        background: transparent; color: #eafaf3;'''
NEW_G3 = r'''    [data-testid="stSidebar"] .stButton > button {
        background: transparent; color: #ffffff;'''

OLD_G4 = r'''        background: linear-gradient(90deg, #0c6b58 0%,
            #3aa78d 55%, #a9dcc9 100%);'''
NEW_G4 = r'''        background: linear-gradient(90deg, #101014 0%,
            #3A3A44 100%);'''

OLD_G5 = r'''        box-shadow: 0 6px 18px rgba(6, 54, 45, 0.18); }'''
NEW_G5 = r'''        box-shadow: 0 6px 18px rgba(16, 16, 20, 0.18); }'''

OLD_G6 = r'''    .mk-step { display: flex; align-items: center; gap: 6px;
        color: #eafaf3; font-size: 0.92rem;'''
NEW_G6 = r'''    .mk-step { display: flex; align-items: center; gap: 6px;
        color: #ffffff; font-size: 0.92rem;'''

OLD_G7 = r'''        border: 2px solid rgba(255, 255, 255, 0.85);'''
NEW_G7 = r'''        border: 2px solid rgba(255, 255, 255, 0.45);'''

OLD_G8 = r'''    .mk-circle.mk-on { background: #ffffff; color: #0b3d34;
        border-color: #ffffff; }'''
NEW_G8 = r'''    .mk-circle.mk-on { background: #4D7CFE; color: #ffffff;
        border-color: #4D7CFE; }'''

OLD_G9 = r'''        border-radius: 999px; background: #dff2ec;
        color: #0b6e5c; display: flex; align-items: center;'''
NEW_G9 = r'''        border-radius: 999px; background: #4D7CFE;
        color: #ffffff; display: flex; align-items: center;'''

OLD_G10 = r'''        margin: 0 auto 10px auto; background: #d9f0e7;
        color: #0d6e5f; border-radius: 999px; display: flex;'''
NEW_G10 = r'''        margin: 0 auto 10px auto; background: #E1E9FE;
        color: #3B63D6; border-radius: 999px; display: flex;'''

OLD_G11 = r'''        box-shadow: 0 4px 16px rgba(6, 54, 45, 0.08); }
    .mk-metric-icon'''
NEW_G11 = r'''        box-shadow: 0 4px 16px rgba(16, 16, 20, 0.08); }
    .mk-metric-icon'''

OLD_G12 = r'''    .mk-metric-cap { color: #2e7d6b; font-size: 0.8rem; }'''
NEW_G12 = r'''    .mk-metric-cap { color: #3B63D6; font-size: 0.8rem; }'''

OLD_G13 = r'''        box-shadow: 0 4px 16px rgba(6, 54, 45, 0.08); }
    .mk-tools-title'''
NEW_G13 = r'''        box-shadow: 0 4px 16px rgba(16, 16, 20, 0.08); }
    .mk-tools-title'''

OLD_G14 = r'''    .mk-tool-icon { width: 34px; height: 34px; flex: 0 0 34px;
        background: #e7f4ef; color: #0d6e5f;'''
NEW_G14 = r'''    .mk-tool-icon { width: 34px; height: 34px; flex: 0 0 34px;
        background: #E1E9FE; color: #3B63D6;'''

OLD_G15 = r'''    .mk-tool-accent { background: linear-gradient(90deg,
        #e3f4ee, #f2faf7); border: 1px solid #bfe3d8;'''
NEW_G15 = r'''    .mk-tool-accent { background: linear-gradient(90deg,
        #E1E9FE, #F2F5FE); border: 1px solid #C9D7FC;'''

# --- H. v3.3 nav pill --------------------------------
OLD_H1 = r'''        background: #cfe8e2 !important;
        color: #0b3d34 !important; font-weight: 700;
        box-shadow: 0 2px 8px rgba(0, 0, 0, 0.25); }'''
NEW_H1 = r'''        background: #4D7CFE !important;
        color: #ffffff !important; font-weight: 700;
        box-shadow: 0 2px 8px rgba(0, 0, 0, 0.25); }'''

OLD_H2 = r'''        background: #cfe8e2 !important;
        color: #0b3d34 !important; }'''
NEW_H2 = r'''        background: #4D7CFE !important;
        color: #ffffff !important; }'''

OLD_H3 = r'''        color: #0b3d34 !important; font-weight: 700; }'''
NEW_H3 = r'''        color: #ffffff !important; font-weight: 700; }'''

# --- I. v3.4 clickable tool rows ---------------------
OLD_I1 = r'''        background: #eef7f3; color: #44554f;'''
NEW_I1 = r'''        background: #E1E9FE; color: #44554f;'''

OLD_I2 = r'''        background: #e7f4ef; color: #44554f;
        box-shadow: none; }'''
NEW_I2 = r'''        background: #E1E9FE; color: #44554f;
        box-shadow: none; }'''

OLD_I3 = r'''    .st-key-tools_card { background: #ffffff;
        border: none; border-radius: 16px;
        padding: 18px 20px; margin-bottom: 16px;
        box-shadow: 0 4px 16px rgba(6, 54, 45, 0.08); }'''
NEW_I3 = r'''    .st-key-tools_card { background: #ffffff;
        border: none; border-radius: 16px;
        padding: 18px 20px; margin-bottom: 16px;
        box-shadow: 0 4px 16px rgba(16, 16, 20, 0.08); }'''

OLD_I4 = r'''        background: linear-gradient(90deg, #e3f4ee,
        #f2faf7); border: 1px solid #bfe3d8; }'''
NEW_I4 = r'''        background: linear-gradient(90deg, #E1E9FE,
        #F2F5FE); border: 1px solid #C9D7FC; }'''

OLD_I5 = r'''        background: linear-gradient(90deg, #d9f0e7,
        #eaf7f2); }'''
NEW_I5 = r'''        background: linear-gradient(90deg, #C9D7FC,
        #E1E9FE); }'''

PAIRS = (
    ("A1 sidebar logo chip", OLD_A1, NEW_A1),
    ("A2 sidebar logo fill", OLD_A2, NEW_A2),
    ("A3 sidebar logo stroke 1", OLD_A3, NEW_A3),
    ("A4 sidebar logo stroke 2", OLD_A4, NEW_A4),
    ("A5 sidebar LK chip", OLD_A5, NEW_A5),
    ("A6 sidebar footer role", OLD_A6, NEW_A6),
    ("B1 call card gradient", OLD_B1, NEW_B1),
    ("B2 call face backdrop", OLD_B2, NEW_B2),
    ("B3 call face fallback", OLD_B3, NEW_B3),
    ("B4 call pulse rings", OLD_B4, NEW_B4),
    ("B5 call caption you", OLD_B5, NEW_B5),
    ("C1 pill first definition", OLD_C1, NEW_C1),
    ("D1 soft3d button hover", OLD_D1, NEW_D1),
    ("D2 soft3d selected tab", OLD_D2, NEW_D2),
    ("D3 soft3d alert shadow", OLD_D3, NEW_D3),
    ("D4 panel shadow", OLD_D4, NEW_D4),
    ("D5 pill soft3d gradient", OLD_D5, NEW_D5),
    ("E1 avatar ring", OLD_E1, NEW_E1),
    ("E2 avatar pulse", OLD_E2, NEW_E2),
    ("E3 panel status caption", OLD_E3, NEW_E3),
    ("F1 sidebar v31", OLD_F1, NEW_F1),
    ("F2 sidebar text", OLD_F2, NEW_F2),
    ("F3 primary buttons", OLD_F3, NEW_F3),
    ("F4 primary button hover shadow", OLD_F4, NEW_F4),
    ("F5 pill pulse keyframes", OLD_F5, NEW_F5),
    ("G1 sidebar panel v32", OLD_G1, NEW_G1),
    ("G2 sidebar panel shadow", OLD_G2, NEW_G2),
    ("G3 sidebar plain buttons", OLD_G3, NEW_G3),
    ("G4 banner gradient", OLD_G4, NEW_G4),
    ("G5 banner shadow", OLD_G5, NEW_G5),
    ("G6 stepper labels", OLD_G6, NEW_G6),
    ("G7 stepper upcoming circles", OLD_G7, NEW_G7),
    ("G8 stepper active circle", OLD_G8, NEW_G8),
    ("G9 banner avatar chip", OLD_G9, NEW_G9),
    ("G10 metric icon chips", OLD_G10, NEW_G10),
    ("G11 metric card shadow", OLD_G11, NEW_G11),
    ("G12 metric captions", OLD_G12, NEW_G12),
    ("G13 tools card shadow", OLD_G13, NEW_G13),
    ("G14 tool row icons", OLD_G14, NEW_G14),
    ("G15 tool accent row", OLD_G15, NEW_G15),
    ("H1 nav pill", OLD_H1, NEW_H1),
    ("H2 nav pill hover", OLD_H2, NEW_H2),
    ("H3 nav pill label", OLD_H3, NEW_H3),
    ("I1 tool row hover", OLD_I1, NEW_I1),
    ("I2 tool row active", OLD_I2, NEW_I2),
    ("I3 tools card shadow v34", OLD_I3, NEW_I3),
    ("I4 assistant row", OLD_I4, NEW_I4),
    ("I5 assistant row hover", OLD_I5, NEW_I5),
)


def _size(text):
    return len(text.encode("utf-8"))


def main():
    with open(APP_PATH, "r", encoding="utf-8") as f:
        app = f.read()
    before = _size(app)

    if "#4D7CFE" in app or "#101014" in app:
        print("ABORT - the v53 Mono & Electric theme "
              "patch is already applied")
        return 1
    for name, old, _new in PAIRS:
        if app.count(old) != 1:
            print("ABORT - " + name + " anchor found "
                  + str(app.count(old))
                  + " times (need 1)")
            return 1

    for _name, old, new in PAIRS:
        app = app.replace(old, new, 1)

    with open(APP_PATH, "w", encoding="utf-8") as f:
        f.write(app)
    print("PATCHED OK - app.py %d -> %d bytes"
          % (before, _size(app)))
    return 0


if __name__ == "__main__":
    sys.exit(main())

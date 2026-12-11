# Voice input for the assistant panel - src/voice.py
# Turns a microphone recording into text with Deepgram's
# speech-to-text API (model nova-3), so the panel can take
# spoken questions. The API key is NOT in this file: it is
# read from the DEEPGRAM_API_KEY environment variable (.env
# locally) or from Streamlit Secrets on the web app - the
# same pattern as the Anthropic key.
#
# transcribe(audio_bytes) returns (text, error):
#   ("what the user said", "") on success,
#   ("", "reason") when something went wrong,
#   ("", "") when the recording held no speech.

import os

import requests

_URL = "https://api.deepgram.com/v1/listen"
# v51: language "multi" is Nova-3's multilingual mode
# (55 languages including Hindi, native code-switching
# on the same /v1/listen endpoint); the hints bias
# detection toward the two languages Mira's users
# actually speak. Hindi alone would be language "hi" -
# "multi" keeps English working in the same recording.
_PARAMS = {"model": "nova-3", "smart_format": "true",
           "language": "multi",
           "language_hint": ["en", "hi"]}


def _api_key():
    key = os.getenv("DEEPGRAM_API_KEY")
    if key:
        return key
    try:
        import streamlit as st

        return st.secrets["DEEPGRAM_API_KEY"]
    except Exception:
        return None


def transcribe(audio_bytes):
    key = _api_key()
    if not key:
        return "", ("No Deepgram API key found. Add "
                    "DEEPGRAM_API_KEY to .env or Streamlit "
                    "Secrets.")
    try:
        resp = requests.post(
            _URL,
            params=_PARAMS,
            headers={"Authorization": "Token " + key,
                     "Content-Type": "audio/wav"},
            data=audio_bytes,
            timeout=60,
        )
    except Exception as exc:
        return "", "Could not reach the speech service: " + str(exc)
    if resp.status_code != 200:
        return "", ("The speech service answered with status "
                    + str(resp.status_code) + ".")
    try:
        data = resp.json()
        text = (data["results"]["channels"][0]
                ["alternatives"][0]["transcript"])
    except Exception:
        return "", "The speech service sent back an unreadable reply."
    return (text or "").strip(), ""
# --- Mira's voice (v46): text -> spoken audio ---------------
# speak(text) returns (audio_bytes, error) in the same style
# as transcribe: (b"mp3...", "") on success, (b"", "reason")
# when something went wrong. Uses the SAME Deepgram key as
# transcribe (see _api_key). The voice is Deepgram's Aura
# "asteria" - a warm, friendly American female voice.

import re as _re

_SPEAK_URL = "https://api.deepgram.com/v1/speak"
_SPEAK_PARAMS = {"model": "aura-asteria-en", "encoding": "mp3"}

# v51: Aura and Aura-2 have no Hindi voice (Aura is
# English only; Aura-2 adds Spanish, German, French,
# Dutch, Italian and Japanese). Hindi lives in the
# Flux TTS family, served on /v2/speak (batch REST,
# MP3 by default, same Token auth, same key).
# flux-anjali-hi - a warm Indian female Hindi voice,
# listed for financial services - is Mira's Hindi
# voice, picked per reply by _voice_for below.
_HINDI_SPEAK_URL = "https://api.deepgram.com/v2/speak"
_HINDI_SPEAK_PARAMS = {"model": "flux-anjali-hi"}


# v62: Roman Hindi (Hinglish) detection for
# _voice_for. Mira's chat rules make her answer
# Hinglish in Latin letters when the user writes or
# speaks that way, and v51's picker only recognised
# Devanagari - so a Roman Hindi reply was read out
# by the English Aura voice, Hindi words pronounced
# as if they were English (the American-accent
# Hindi Lovish reported). The words below are
# everyday Roman-Hindi words that do not occur in
# ordinary English replies; near-misses like "to",
# "main", "par" and "hi" are deliberately left out
# - they are common English words too.
_HINDI_WORDS = frozenset("""
    hai hain nahi nahin mera meri mere mujhe aap
    aapka aapki aapke tum tumhara hum hamara kya
    kyun kyon kab kahan kaise kaun kitna kitne aur
    lekin magar kyunki isliye agar jab tab bhi toh
    theek achha accha bahut zyada abhi phir pehle
    aaj kal wala wali wale liye saath andar bahar
    chalo haan ji gaya gayi gaye raha rahi rahe
    hua hue hui tha thi hoga hogi chahiye karo
    karna karne karke batao bataiye samajh samjhao
    dekho suno bolo mila mili mile diya liya aaya
    aayi jao aao khaata khaate hisaab hisab paisa
    paise
    """.split())


def _looks_hindi_roman(clean_text):
    """True when a Latin-script reply is really
    Hindi (Hinglish) rather than English: enough of
    its words are everyday Roman-Hindi words.
    Conservative on purpose - a plain English reply
    must never flip to the Hindi voice by accident."""
    _words = _re.findall(r"[a-z]+",
                         clean_text.lower())
    if len(_words) < 2:
        return False
    _hits = sum(1 for _w in _words
                if _w in _HINDI_WORDS)
    if _hits >= 5:
        return True
    if _hits >= 3 and _hits >= 0.15 * len(_words):
        return True
    return _hits >= 2 and _hits >= 0.5 * len(_words)


def _voice_for(clean_text):
    """Pick the TTS endpoint + params for a cleaned
    reply, by the reply's own language (v62): Hindi
    in Devanagari script, and Hindi in Latin letters
    (Roman Hindi / Hinglish), both go to the Flux
    Hindi voice on /v2/speak; English keeps Mira's
    Aura voice on /v1/speak, exactly as before."""
    for _ch in clean_text:
        if "\u0900" <= _ch <= "\u097f":
            return _HINDI_SPEAK_URL, _HINDI_SPEAK_PARAMS
    if _looks_hindi_roman(clean_text):
        return _HINDI_SPEAK_URL, _HINDI_SPEAK_PARAMS
    return _SPEAK_URL, _SPEAK_PARAMS


def _speech_text(text):
    """Make a chat reply safe to say out loud: strip markdown
    and emoji, collapse whitespace, and cap the length at the
    last full sentence under ~700 characters, so a spoken
    reply stays short and costs almost nothing."""
    t = text or ""
    t = _re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = _re.sub(r"[*_#`>]", "", t)
    t = _re.sub(r"^\s*[-\u2022]\s*", "", t, flags=_re.M)
    t = "".join(
        ch for ch in t
        if not (0x1F000 <= ord(ch) <= 0x1FAFF
                or 0x2600 <= ord(ch) <= 0x27BF
                or ord(ch) in (0xFE0F, 0x200D)))
    t = _re.sub(r"\s+", " ", t).strip()
    if len(t) > 700:
        cut = t[:700]
        end = max(cut.rfind(". "), cut.rfind("! "),
                  cut.rfind("? "), cut.rfind("। "))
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
            _voice_for(clean)[0],
            params=_voice_for(clean)[1],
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
# --- Call Mira (v47): short-lived token for the browser -----
# call_token() mints a temporary Deepgram token (JWT) via
# /v1/auth/grant, using the SAME _api_key() as transcribe and
# speak. The browser uses the token - never the real key -
# to open the Voice Agent WebSocket. The token only has to
# be valid for the handshake; the call stays up after it
# expires. Returns (token, None) on success, or
# (None, "reason") when something went wrong.

_GRANT_URL = "https://api.deepgram.com/v1/auth/grant"


def call_token(ttl_seconds=600):
    key = _api_key()
    if not key:
        return None, ("No Deepgram API key found. Add "
                      "DEEPGRAM_API_KEY to .env or Streamlit "
                      "Secrets.")
    try:
        resp = requests.post(
            _GRANT_URL,
            headers={"Authorization": "Token " + key,
                     "Content-Type": "application/json"},
            json={"ttl_seconds": int(ttl_seconds)},
            timeout=30,
        )
    except Exception as exc:
        return None, ("Could not reach the voice service: "
                      + str(exc))
    if resp.status_code != 200:
        return None, ("The voice service answered with status "
                      + str(resp.status_code)
                      + " while starting the call.")
    try:
        token = resp.json()["access_token"]
    except Exception:
        return None, ("The voice service sent back an "
                      "unreadable reply.")
    if not token:
        return None, "The voice service did not return a token."
    return token, None

# --- Call Mira local mode (v48): the raw key itself --------
# raw_key() returns the Deepgram API key itself, using the
# exact same lookup as transcribe/speak/call_token - it calls
# their shared _api_key() (the DEEPGRAM_API_KEY environment
# variable / .env first, then Streamlit Secrets). Returns
# None when no key is configured. It exists ONLY for the
# local call mode in app.py: on his own computer the browser
# connects to the Voice Agent with the raw key (WebSocket
# subprotocol "token") because a Default-role key cannot
# mint /v1/auth/grant tokens - that endpoint needs a Member
# key. NEVER use this on the public site: the v47 token
# flow above stays the default there.

def raw_key():
    return _api_key()

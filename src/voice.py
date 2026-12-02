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
_PARAMS = {"model": "nova-3", "smart_format": "true",
           "detect_language": "true"}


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

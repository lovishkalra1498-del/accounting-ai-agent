"""mira_hindi_patch.py - v51: Mira speaks Hindi.

Why: Lovish is bilingual. He types and talks to Mira in
Hindi and Hinglish as naturally as in English, but until
now every part of Mira assumed English: her chat prompt
never said she may answer in Hindi, the microphone
transcription ran Nova-3 in detect-language mode, her
spoken replies always used the English Aura voice, and
the live call listened in English only.

What the Deepgram facts allow (verified 2026-12-10
against developers.deepgram.com - see the v51 README):

- Speech-to-text: Nova-3 with language="multi" is
  Deepgram's multilingual mode - 55 languages including
  Hindi ("hi"), with native mid-sentence code-switching
  and an optional repeatable language_hint. Same
  /v1/listen endpoint, same key.
- Text-to-speech: Aura is English only and Aura-2 covers
  seven languages (en, es, de, fr, nl, it, ja) - there
  is NO Hindi Aura voice. Hindi lives in the newer Flux
  TTS family on /v2/speak (batch REST, MP3 by default,
  same Token auth): flux-anjali-hi is a warm Indian
  female Hindi voice, listed for financial services -
  Mira's Hindi voice.
- Voice Agent (the live call): listen accepts Nova-3
  with language "multi". The speak side uses ONE voice
  per session; a Hindi Flux voice would speak the whole
  call, English included, so the call keeps Mira's
  established Asteria voice and her think prompt now
  tells her to answer Hindi in Roman (Latin-letter)
  Hindi, which that voice can pronounce. Panel spoken
  replies have no such limit - they are made one reply
  at a time, so each reply picks its own voice.

What changes (seven anchored edits):

chat.py (1 edit):
1. Mira's RULES gain a language rule: reply in the
   language and script the user uses - English in
   English, Hindi in Devanagari script, Hinglish in
   Latin letters - keeping accounting words in their
   usual English form, and never refusing or commenting
   on a language switch. RULES_ATTACH builds on RULES,
   so file answers follow the same rule.

voice.py (4 edits):
2. transcribe() now sends language="multi" with
   language_hint ["en", "hi"] instead of
   detect_language, so spoken Hindi and Hindi-English
   code-switching transcribe properly while English
   keeps working.
3. speak() gains a per-reply voice picker, _voice_for:
   any Devanagari character in the cleaned reply routes
   it to the Flux Hindi voice (POST /v2/speak,
   model flux-anjali-hi); anything else keeps the
   existing Aura Asteria call on /v1/speak, untouched.
   Errors still come back as (b"", "reason") - speak
   never raises.
4. _speech_text's sentence-end search also recognises
   the Hindi danda, so a long Hindi reply is trimmed at
   a sentence boundary instead of mid-word.

app.py (2 edits):
5. The Call Mira Settings listen provider gains
   "language": "multi" (Nova-3 multilingual), so the
   call understands Hindi and English in one call.
6. The call think prompt gains a language rule: if the
   user speaks Hindi, reply in short Roman-Hindi
   sentences (Latin letters only, never Devanagari -
   her call voice cannot read it), accounting words in
   English; if the user speaks English, reply in
   English; switch whenever the user does, without
   comment. The v50.2 helper appends its ATTACHED FILE
   note to this same prompt, so the two compose.

Behaviour preserved exactly: persona and the
draft/decide rule, token minting and local call mode,
captions and barge-in, attachment reading and the
v50.2 note, and every English path byte-for-byte in
behaviour (English replies still go to aura-asteria-en
on /v1/speak with the same params).

Honest limits: on the live call Mira UNDERSTANDS Hindi
fully but SPEAKS it in Roman Hindi through her English
voice - clear Hinglish, not a native Hindi voice; the
panel's spoken replies do use the real Hindi voice.
The call greeting stays English. A call is one voice
per session, so a full native-Hindi call would mean
swapping the call's speak model to flux-anjali-hi and
letting it speak the English parts too - not done here.

Run from the project root:
    .venv/bin/python mira_hindi_patch.py
Aborts, changing nothing, if any anchor is not found
exactly once or the patch is already applied.
"""
import sys

CHAT_PATH = "src/chat.py"
VOICE_PATH = "src/voice.py"
APP_PATH = "src/app.py"

# --- chat.py: the language rule in Mira's RULES --------
OLD_C1 = r'''    "why it is there. Never post a journal. Always end by "
    "reminding the user to check and approve everything."
)'''

NEW_C1 = r'''    "why it is there. Never post a journal. Always end by "
    "reminding the user to check and approve everything. "
    "Language: always reply in the language and script "
    "the user uses. If the user writes in English, reply "
    "in English. If the user writes in Hindi in Devanagari "
    "script, reply in Hindi in Devanagari script. If the "
    "user writes Hinglish (Hindi in Latin letters), reply "
    "in Hinglish in Latin letters. Keep accounting words "
    "such as debit, credit, journal and reconciliation in "
    "their usual English form. Never refuse, apologise "
    "for, or comment on a change of language - just "
    "answer in the user's language."
)'''

# --- voice.py: multilingual transcription -------------
OLD_V1 = r'''_PARAMS = {"model": "nova-3", "smart_format": "true",
           "detect_language": "true"}'''

NEW_V1 = r'''# v51: language "multi" is Nova-3's multilingual mode
# (55 languages including Hindi, native code-switching
# on the same /v1/listen endpoint); the hints bias
# detection toward the two languages Mira's users
# actually speak. Hindi alone would be language "hi" -
# "multi" keeps English working in the same recording.
_PARAMS = {"model": "nova-3", "smart_format": "true",
           "language": "multi",
           "language_hint": ["en", "hi"]}'''

# --- voice.py: the Hindi voice for spoken replies -----
OLD_V2 = r'''_SPEAK_URL = "https://api.deepgram.com/v1/speak"
_SPEAK_PARAMS = {"model": "aura-asteria-en", "encoding": "mp3"}'''

NEW_V2 = r'''_SPEAK_URL = "https://api.deepgram.com/v1/speak"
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


def _voice_for(clean_text):
    """Pick the TTS endpoint + params for a cleaned
    reply: any Devanagari character (U+0900-U+097F)
    means the reply is Hindi and goes to the Flux
    Hindi voice; anything else keeps Mira's Aura
    voice on /v1/speak."""
    for _ch in clean_text:
        if "\u0900" <= _ch <= "\u097f":
            return _HINDI_SPEAK_URL, _HINDI_SPEAK_PARAMS
    return _SPEAK_URL, _SPEAK_PARAMS'''

# --- voice.py: Hindi sentence ends in _speech_text ----
OLD_V3 = r'''        end = max(cut.rfind(". "), cut.rfind("! "),
                  cut.rfind("? "))'''

NEW_V3 = r'''        end = max(cut.rfind(". "), cut.rfind("! "),
                  cut.rfind("? "), cut.rfind("। "))'''

# --- voice.py: speak() routes by reply language -------
OLD_V4 = r'''        resp = requests.post(
            _SPEAK_URL,
            params=_SPEAK_PARAMS,'''

NEW_V4 = r'''        resp = requests.post(
            _voice_for(clean)[0],
            params=_voice_for(clean)[1],'''

# --- app.py: the call listens multilingual ------------
OLD_A1 = r'''        "listen": {"provider": {"type": "deepgram",
                                "model": "nova-3"}},'''

NEW_A1 = r'''        "listen": {"provider": {"type": "deepgram",
                                "model": "nova-3",
                                "language": "multi"}},'''

# --- app.py: the call think prompt language rule ------
OLD_A2 = r'''If you do not know something, say so simply and suggest what to check.'''

NEW_A2 = r'''If you do not know something, say so simply and suggest what to check. The user may speak to you in English or in Hindi, and your listening understands both. If the user speaks Hindi, reply in Hindi written in Latin letters only (Roman Hindi, the way people type Hinglish), never in Devanagari script, because your voice reads Latin letters naturally and cannot read Devanagari. Keep Hindi replies to one to three short sentences, and keep accounting words like debit, credit and reconciliation in English. If the user speaks English, reply in English. Switch languages whenever the user does, and never comment on the switch.'''


def _size(text):
    return len(text.encode("utf-8"))


def main():
    with open(CHAT_PATH, "r", encoding="utf-8") as f:
        chat = f.read()
    with open(VOICE_PATH, "r", encoding="utf-8") as f:
        voice = f.read()
    with open(APP_PATH, "r", encoding="utf-8") as f:
        app = f.read()
    sizes = (("chat.py", _size(chat)),
             ("voice.py", _size(voice)),
             ("app.py", _size(app)))

    if ("_HINDI_SPEAK_URL" in voice
            or "reply in the language and script" in chat
            or '"language": "multi"' in app):
        print("ABORT - the v51 Hindi patch is already "
              "applied")
        return 1
    for name, text, old in (
            ("chat.py rules", chat, OLD_C1),
            ("voice.py params", voice, OLD_V1),
            ("voice.py speak constants", voice, OLD_V2),
            ("voice.py speech text", voice, OLD_V3),
            ("voice.py speak routing", voice, OLD_V4),
            ("app.py listen", app, OLD_A1),
            ("app.py call prompt", app, OLD_A2)):
        if text.count(old) != 1:
            print("ABORT - " + name + " anchor found "
                  + str(text.count(old))
                  + " times (need 1)")
            return 1

    chat = chat.replace(OLD_C1, NEW_C1, 1)
    voice = voice.replace(OLD_V1, NEW_V1, 1)
    voice = voice.replace(OLD_V2, NEW_V2, 1)
    voice = voice.replace(OLD_V3, NEW_V3, 1)
    voice = voice.replace(OLD_V4, NEW_V4, 1)
    app = app.replace(OLD_A1, NEW_A1, 1)
    app = app.replace(OLD_A2, NEW_A2, 1)

    with open(CHAT_PATH, "w", encoding="utf-8") as f:
        f.write(chat)
    with open(VOICE_PATH, "w", encoding="utf-8") as f:
        f.write(voice)
    with open(APP_PATH, "w", encoding="utf-8") as f:
        f.write(app)
    print("PATCHED OK - chat.py %d -> %d bytes; "
          "voice.py %d -> %d bytes; app.py %d -> %d bytes"
          % (sizes[0][1], _size(chat),
             sizes[1][1], _size(voice),
             sizes[2][1], _size(app)))
    return 0


if __name__ == "__main__":
    sys.exit(main())

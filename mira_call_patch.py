"""mira_call_patch.py - v47: Call Mira (real-time voice).

Two files change:
1. src/voice.py gains call_token(): it mints a short-lived
   Deepgram token (JWT) from the /v1/auth/grant endpoint,
   using the SAME _api_key() helper as transcribe/speak, so
   the browser can open a Voice Agent WebSocket without the
   real API key ever leaving the server.
2. src/app.py: the assistant panel gains a "Call Mira"
   button. Tapping it mints a token, then renders a call
   card (streamlit components.html) that talks to the
   Deepgram Voice Agent API directly from the browser:
   microphone PCM in, Mira's voice out, live captions,
   barge-in (talk over her and she stops), and her avatar
   glowing while she speaks. Think = Anthropic Claude
   (claude-haiku-4-5, Deepgram-managed), listen = nova-3,
   speak = aura-asteria-en - the same voice as v46.

Every replacement is anchored on an exact string that must
appear exactly once; if any anchor is missing or duplicated
the script aborts and changes NOTHING.

Run from the project root:  .venv/bin/python mira_call_patch.py
"""

import io
import os
import sys

# ---------------------------------------------------------------- voice.py
VOICE_ADD = '''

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
'''

VOICE_ANCHOR = '    return resp.content, ""'

# ------------------------------------------------------- Mira's call setup
CALL_PROMPT = (
    "You are Mira, the friendly AI assistant inside an "
    "accounting agent. If anyone asks your name or who you "
    "are, say: I am Mira. You are warm and encouraging. You "
    "are speaking out loud in a live voice call, so keep "
    "every reply short: one to three sentences, in simple, "
    "plain, spoken language. Never use markdown, bullet "
    "points, numbered lists, headings, or symbols. Say "
    "amounts and numbers naturally, the way a person says "
    "them out loud. Ask one question at a time. You help "
    "with accounting questions: what an error means, why an "
    "item did not match, what a draft journal means, and "
    "month-end close steps, explained one step at a time. "
    "You draft and suggest only - the accountant reviews "
    "and decides; you never post, send, pay, or change "
    "anything yourself. If you do not know something, say "
    "so simply and suggest what to check."
)

CALL_SETTINGS_SRC = (
    "_MIRA_CALL_SETTINGS = {\n"
    '    "type": "Settings",\n'
    '    "experimental": True,\n'
    '    "audio": {\n'
    '        "input": {"encoding": "linear16",\n'
    '                  "sample_rate": 16000},\n'
    '        "output": {"encoding": "linear16",\n'
    '                   "sample_rate": 24000,\n'
    '                   "container": "none"},\n'
    "    },\n"
    '    "agent": {\n'
    '        "listen": {"provider": {"type": "deepgram",\n'
    '                                "model": "nova-3"}},\n'
    '        "think": {\n'
    '            "provider": {"type": "anthropic",\n'
    '                         "model": "claude-haiku-4-5",\n'
    '                         "temperature": 0.6},\n'
    '            "prompt": ' + repr(CALL_PROMPT) + ",\n"
    "        },\n"
    '        "speak": {"provider": {"type": "deepgram",\n'
    '                               "model": "aura-asteria-en"}},\n'
    '        "greeting": "Hi! I\'m Mira, your AI assistant. '
    'Ask me anything about your books.",\n'
    "    },\n"
    "}\n"
)

# ------------------------------------------------------------- call card UI
# Self-contained HTML/JS rendered inside the panel. Three
# placeholders are filled in by app.py at runtime:
# __TOKEN__ (the temporary Deepgram token), __AVATAR__ (her
# face as a data URI, or empty), __SETTINGS__ (the Settings
# JSON). No external assets, no backslashes, no template
# literals - plain, auditable JavaScript.
CALL_HTML = r'''<style>
  body { margin: 0; font-family: -apple-system, "Segoe UI", Roboto, sans-serif; }
  .mira-card { background: linear-gradient(160deg, #14665a, #0d4d44);
    border-radius: 18px; padding: 18px 16px 14px; color: #eafaf3;
    text-align: center; box-sizing: border-box; }
  .mira-face { width: 120px; height: 120px; border-radius: 50%;
    object-fit: cover; margin: 4px auto 8px; display: block;
    background: #0d4d44; }
  .mira-face-fallback { width: 120px; height: 120px; border-radius: 50%;
    margin: 4px auto 8px; display: none; align-items: center;
    justify-content: center; font-size: 52px; font-weight: 700;
    color: #0d4d44; background: #a7e8d5; }
  @keyframes miraListen { 0%,100% { box-shadow: 0 0 0 0 rgba(167,232,213,.45); }
    50% { box-shadow: 0 0 0 10px rgba(167,232,213,0); } }
  @keyframes miraSpeak { 0%,100% { box-shadow: 0 0 0 0 rgba(167,232,213,.75), 0 0 22px 4px rgba(167,232,213,.5); }
    50% { box-shadow: 0 0 0 14px rgba(167,232,213,0), 0 0 34px 10px rgba(167,232,213,.75); } }
  .listening { animation: miraListen 2.2s ease-in-out infinite; }
  .speaking { animation: miraSpeak 1.1s ease-in-out infinite; }
  .mira-status { font-size: 15px; font-weight: 600; min-height: 20px; margin: 2px 0 8px; }
  .mira-caps { text-align: left; background: rgba(0,0,0,.18);
    border-radius: 10px; padding: 8px 10px; height: 112px;
    overflow-y: auto; font-size: 13px; line-height: 1.45; }
  .mira-caps .you { color: #cdeee2; }
  .mira-caps .mira { color: #ffffff; }
  .mira-caps .who { font-weight: 700; opacity: .85; }
  .mira-end { margin-top: 12px; background: #d64545; color: #ffffff;
    border: none; border-radius: 999px; padding: 9px 22px;
    font-size: 14px; font-weight: 700; cursor: pointer; }
  .mira-end:disabled { opacity: .5; cursor: default; }
  .mira-err { color: #ffd9d9; font-size: 13px; margin-top: 8px; min-height: 16px; }
</style>
<div class="mira-card" id="miraCard">
  <img id="miraFace" class="mira-face" src="__AVATAR__" alt="Mira">
  <div id="miraFaceFallback" class="mira-face-fallback">M</div>
  <div id="miraStatus" class="mira-status">Connecting...</div>
  <div id="miraCaps" class="mira-caps"><div data-ph="1" style="opacity:.75">Your conversation will appear here.</div></div>
  <button id="miraEnd" class="mira-end">&#128244; End call</button>
  <div id="miraErr" class="mira-err"></div>
</div>
<script>
(function () {
  var TOKEN = "__TOKEN__";
  var SETTINGS = __SETTINGS__;
  var WS_URL = "wss://agent.deepgram.com/v1/agent/converse";
  var IN_RATE = 16000, OUT_RATE = 24000;
  var statusEl = document.getElementById("miraStatus");
  var capsEl = document.getElementById("miraCaps");
  var errEl = document.getElementById("miraErr");
  var faceEl = document.getElementById("miraFace");
  var fbEl = document.getElementById("miraFaceFallback");
  var endBtn = document.getElementById("miraEnd");
  if (!faceEl.getAttribute("src")) {
    faceEl.style.display = "none";
    fbEl.style.display = "flex";
  }
  var ws = null, actx = null, micStream = null;
  var micNode = null, micSrc = null;
  var keepAlive = null, drainTimer = null;
  var nextStart = 0, sources = [], serverDone = false;
  var ended = false, ready = false;

  function setStatus(t) { statusEl.textContent = t; }
  function showErr(t) { errEl.textContent = t; }
  function setFace(cls) {
    faceEl.classList.remove("listening", "speaking");
    fbEl.classList.remove("listening", "speaking");
    if (cls) { faceEl.classList.add(cls); fbEl.classList.add(cls); }
  }
  function addCaption(who, text) {
    var ph = capsEl.querySelector("[data-ph]");
    if (ph) { ph.remove(); }
    var div = document.createElement("div");
    div.className = (who === "You") ? "you" : "mira";
    var b = document.createElement("span");
    b.className = "who";
    b.textContent = who + ": ";
    div.appendChild(b);
    div.appendChild(document.createTextNode(text));
    capsEl.appendChild(div);
    while (capsEl.children.length > 8) {
      capsEl.removeChild(capsEl.firstChild);
    }
    capsEl.scrollTop = capsEl.scrollHeight;
  }

  function playChunk(buf) {
    if (!actx) { return; }
    var n = Math.floor(buf.byteLength / 2);
    if (n === 0) { return; }
    var view = new DataView(buf);
    var audioBuf = actx.createBuffer(1, n, OUT_RATE);
    var ch = audioBuf.getChannelData(0);
    for (var i = 0; i < n; i++) {
      ch[i] = view.getInt16(i * 2, true) / 32768;
    }
    var src = actx.createBufferSource();
    src.buffer = audioBuf;
    src.connect(actx.destination);
    var start = Math.max(actx.currentTime + 0.05, nextStart);
    src.start(start);
    nextStart = start + audioBuf.duration;
    sources.push(src);
    src.onended = function () {
      var ix = sources.indexOf(src);
      if (ix >= 0) { sources.splice(ix, 1); }
    };
    setFace("speaking");
    setStatus("Mira is speaking...");
  }
  function flushPlayback() {
    for (var i = 0; i < sources.length; i++) {
      try { sources[i].onended = null; sources[i].stop(); } catch (e) {}
    }
    sources = [];
    if (actx) { nextStart = actx.currentTime; }
    serverDone = false;
  }

  function downsample(f32, fromRate) {
    if (fromRate === IN_RATE) { return f32; }
    var ratio = fromRate / IN_RATE;
    var outLen = Math.floor(f32.length / ratio);
    var out = new Float32Array(outLen);
    for (var i = 0; i < outLen; i++) {
      var pos = i * ratio;
      var idx = Math.floor(pos);
      var frac = pos - idx;
      var a = f32[idx];
      var b = (idx + 1 < f32.length) ? f32[idx + 1] : a;
      out[i] = a + (b - a) * frac;
    }
    return out;
  }
  function floatTo16(f32) {
    var out = new Int16Array(f32.length);
    for (var i = 0; i < f32.length; i++) {
      var s = Math.max(-1, Math.min(1, f32[i]));
      out[i] = (s < 0) ? s * 32768 : s * 32767;
    }
    return out;
  }
  function startMic() {
    micSrc = actx.createMediaStreamSource(micStream);
    micNode = actx.createScriptProcessor(4096, 1, 1);
    micSrc.connect(micNode);
    micNode.connect(actx.destination);
    micNode.onaudioprocess = function (e) {
      if (!ready || !ws || ws.readyState !== 1) { return; }
      var f32 = e.inputBuffer.getChannelData(0);
      var i16 = floatTo16(downsample(f32, actx.sampleRate));
      if (i16.length > 0) { ws.send(i16.buffer); }
    };
  }

  function onMessage(ev) {
    if (typeof ev.data !== "string") { playChunk(ev.data); return; }
    var msg = null;
    try { msg = JSON.parse(ev.data); } catch (e) { return; }
    if (!msg || !msg.type) { return; }
    if (msg.type === "Welcome") {
      ws.send(JSON.stringify(SETTINGS));
    } else if (msg.type === "SettingsApplied") {
      ready = true;
      setFace("listening");
      setStatus("Listening - just talk");
      startMic();
    } else if (msg.type === "ConversationText") {
      if (msg.content) {
        addCaption(msg.role === "user" ? "You" : "Mira", msg.content);
      }
    } else if (msg.type === "UserStartedSpeaking") {
      flushPlayback();
      setFace("listening");
      setStatus("Listening - just talk");
    } else if (msg.type === "AgentThinking") {
      if (sources.length === 0) { setStatus("Mira is thinking..."); }
    } else if (msg.type === "AgentStartedSpeaking") {
      setFace("speaking");
      setStatus("Mira is speaking...");
    } else if (msg.type === "AgentAudioDone") {
      serverDone = true;
    } else if (msg.type === "Error") {
      showErr("Something went wrong on the call: " +
        (msg.description || msg.message || "connection error") +
        ". You can end the call and try again.");
    }
  }

  function endCall() {
    if (ended) { return; }
    ended = true;
    if (keepAlive) { clearInterval(keepAlive); }
    if (drainTimer) { clearInterval(drainTimer); }
    if (micNode) { try { micNode.disconnect(); } catch (e) {} }
    if (micSrc) { try { micSrc.disconnect(); } catch (e) {} }
    if (micStream) {
      micStream.getTracks().forEach(function (t) { t.stop(); });
    }
    flushPlayback();
    if (ws) { try { ws.close(); } catch (e) {} }
    if (actx) { try { actx.close(); } catch (e) {} }
    setFace(null);
    setStatus("Call ended - tap Call Mira to talk again.");
    endBtn.disabled = true;
  }

  function start() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      setStatus("This browser cannot use the microphone here.");
      showErr("Please open the app in Chrome and allow microphone access.");
      return;
    }
    navigator.mediaDevices.getUserMedia({ audio: true }).then(function (stream) {
      micStream = stream;
      var AC = window.AudioContext || window.webkitAudioContext;
      actx = new AC();
      if (actx.state === "suspended") { actx.resume(); }
      nextStart = 0;
      ws = new WebSocket(WS_URL, ["bearer", TOKEN]);
      ws.binaryType = "arraybuffer";
      ws.onopen = function () { setStatus("Connected - saying hello..."); };
      ws.onmessage = onMessage;
      ws.onerror = function () {
        if (!ended) {
          showErr("The call connection hit a problem. Please end the call and try again.");
        }
      };
      ws.onclose = function () {
        if (!ended) {
          setFace(null);
          setStatus("Call disconnected.");
        }
      };
      keepAlive = setInterval(function () {
        if (ws && ws.readyState === 1) {
          ws.send(JSON.stringify({ type: "KeepAlive" }));
        }
      }, 8000);
      drainTimer = setInterval(function () {
        if (serverDone && actx && sources.length === 0 &&
            actx.currentTime >= nextStart - 0.05) {
          serverDone = false;
          setFace("listening");
          setStatus("Listening - just talk");
        }
      }, 200);
    }).catch(function () {
      setStatus("Microphone is blocked.");
      showErr("Please allow microphone access for this site, then end the call and tap Call Mira again.");
    });
  }

  endBtn.addEventListener("click", endCall);
  document.getElementById("miraCard").addEventListener("click", function () {
    if (actx && actx.state === "suspended") { actx.resume(); }
  });
  start();
})();
</script>
'''

# ------------------------------------------------------------------ app.py
# Pair 1: import call_token, then the call constants block
# (settings + card HTML) right after the voice imports.
IMPORT_OLD = "from src.voice import speak as _speak_voice"
IMPORT_NEW = (
    "from src.voice import speak as _speak_voice\n"
    "from src.voice import call_token as _call_token\n"
    "\n"
    "# --- v47: Call Mira - real-time voice conversation ---\n"
    "# A \"Call Mira\" button in the panel mints a short-lived\n"
    "# Deepgram token (voice.call_token) and renders the call\n"
    "# card below: the browser talks straight to the Deepgram\n"
    "# Voice Agent API (listen nova-3, think Claude Haiku,\n"
    "# speak aura-asteria-en - Mira's v46 voice). The real\n"
    "# API key never leaves the server.\n"
    + CALL_SETTINGS_SRC
    + "_MIRA_CALL_HTML = " + chr(34) * 3 + CALL_HTML
    + chr(34) * 3 + "\n"
)

# Pair 2: Call button + call card, right under the v46
# voice toggle in the panel.
TOGGLE_OLD = (
    '        st.toggle("\\U0001F50A Mira speaks her replies",\n'
    '                  key="mira_voice_on", value=True)'
)
TOGGLE_NEW = TOGGLE_OLD + (
    "\n"
    '        if st.session_state.get("mira_call"):\n'
    '            import time as _time\n'
    '            _tok = st.session_state.get("mira_call_token")\n'
    '            _tok_age = _time.time() - st.session_state.get(\n'
    '                "mira_call_token_at", 0)\n'
    '            if not _tok or _tok_age > 120:\n'
    '                _tok, _tok_err = _call_token()\n'
    '                if _tok_err or not _tok:\n'
    '                    st.session_state["mira_call"] = False\n'
    '                    st.error("\\U0001F4DE " + (\n'
    '                        _tok_err or\n'
    '                        "Could not start the call."))\n'
    '                    _tok = None\n'
    '                else:\n'
    '                    st.session_state["mira_call_token"] = (\n'
    '                        _tok)\n'
    '                    st.session_state["mira_call_token_at"] = (\n'
    '                        _time.time())\n'
    '            if _tok:\n'
    '                import json as _json\n'
    '                _avatar64 = ""\n'
    '                if _MIRA_AVATAR:\n'
    '                    try:\n'
    '                        import base64 as _b64\n'
    '                        _avatar64 = (\n'
    '                            "data:image/png;base64,"\n'
    '                            + _b64.b64encode(open(\n'
    '                                _MIRA_AVATAR, "rb").read()\n'
    '                            ).decode())\n'
    '                    except Exception:\n'
    '                        _avatar64 = ""\n'
    '                _call_html = _MIRA_CALL_HTML.replace(\n'
    '                    "__TOKEN__", _tok).replace(\n'
    '                    "__AVATAR__", _avatar64).replace(\n'
    '                    "__SETTINGS__",\n'
    '                    _json.dumps(_MIRA_CALL_SETTINGS))\n'
    '                try:\n'
    '                    import streamlit.components.v1 as _components\n'
    '                    _components.html(_call_html, height=460)\n'
    '                except Exception:\n'
    '                    st.caption("The call window could not "\n'
    '                               "load here.")\n'
    '                if st.button("\\U0001F4F4 End call",\n'
    '                             key="mira_call_hide_btn"):\n'
    '                    st.session_state["mira_call"] = False\n'
    '                    st.rerun()\n'
    '        elif st.button("\\U0001F4DE Call Mira",\n'
    '                       key="mira_call_btn",\n'
    '                       help="Talk to Mira out loud, hands-free"):\n'
    '            st.session_state["mira_call"] = True\n'
    '            st.rerun()'
)

APP_PAIRS = [
    (IMPORT_OLD, IMPORT_NEW),
    (TOGGLE_OLD, TOGGLE_NEW),
]


def _read(path):
    with io.open(path, encoding="utf-8") as fh:
        return fh.read()


def _write(path, text):
    with io.open(path, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)


def _size(text):
    return len(text.encode("utf-8"))


def main():
    voice_path = os.path.join("src", "voice.py")
    app_path = os.path.join("src", "app.py")
    for path in (voice_path, app_path):
        if not os.path.exists(path):
            print("ABORT - cannot find " + path +
                  " (run from the project root)")
            return 1

    voice = _read(voice_path)
    app = _read(app_path)
    voice_before, app_before = _size(voice), _size(app)

    # --- check every anchor first; change nothing until all pass
    if voice.count(VOICE_ANCHOR) != 1:
        print("ABORT - voice.py anchor found " +
              str(voice.count(VOICE_ANCHOR)) + " times (need 1)")
        return 1
    if "def call_token(" in voice:
        print("ABORT - voice.py already has call_token()")
        return 1
    for old, _new in APP_PAIRS:
        if app.count(old) != 1:
            print("ABORT - app.py anchor found " +
                  str(app.count(old)) + " times (need 1): " +
                  old.split("\n")[0][:70])
            return 1

    # --- apply
    if not voice.endswith("\n"):
        voice += "\n"
    voice = voice + VOICE_ADD.lstrip("\n")
    for old, new in APP_PAIRS:
        app = app.replace(old, new, 1)

    _write(voice_path, voice)
    _write(app_path, app)
    print("PATCHED OK - voice.py %d -> %d bytes; "
          "app.py %d -> %d bytes"
          % (voice_before, _size(voice), app_before, _size(app)))
    return 0


if __name__ == "__main__":
    sys.exit(main())

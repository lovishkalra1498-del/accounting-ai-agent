# Part 10 chat assistant — src/chat.py
# Clean copy of Step 22 from the step-by-step build guide
# (accounting-ai-agent-build-guide.pdf, Part 10), with two fixes
# verified live on Lovish's account on 2026-11-28:
#   1. Model is claude-opus-5-5 (Lovish's choice). The guide's
#      claude-sonnet-4-5 returned 404 model-not-found on his account.
#   2. The reply text is picked from the first content block that
#      has text. Opus 5.5 can return a ThinkingBlock first, and the
#      guide's msg.content[0].text crashed with
#      AttributeError: 'ThinkingBlock' object has no attribute 'text'.
# The API key is NOT in this file. It lives in .env only:
#   ANTHROPIC_API_KEY=<key from clipboard, never typed or pasted in chat>
# .env is git-ignored, so it can never reach GitHub.
# Test after saving: python -c "from src.chat import ask_chat; print(ask_chat('What does No module named pandas mean?'))"
# Expected: a simple answer with numbered fix steps.

import os

from dotenv import load_dotenv

load_dotenv()


def _api_key():
    key = _api_key()
    if key:
        return key
    try:
        import streamlit as st

        return st.secrets["ANTHROPIC_API_KEY"]
    except Exception:
        return None

RULES = (
    "You are Mira, the friendly AI assistant inside an "
    "accounting agent. If anyone asks your name or who you "
    "are, say: I am Mira. You are warm and encouraging. "
    "You draft and suggest - the accountant reviews and "
    "decides; you never post, send, or change anything "
    "yourself. "
    "Always answer in simple, plain language. "
    "If the user pastes an error, first say what the error means "
    "in one simple sentence, then give numbered steps to fix it. "
    "If asked about an unmatched item, explain the likely reason "
    "and what to check, one step at a time. "
    "If asked about a draft journal, explain what it means and "
    "why it is there. Never post a journal. Always end by "
    "reminding the user to check and approve everything."
)


def ask_chat(question, context=""):
    key = os.getenv("ANTHROPIC_API_KEY")
    if not key:
        return "No API key found. Check the .env file (Step 21)."
    from anthropic import Anthropic

    client = Anthropic(api_key=key)
    msg = client.messages.create(
        model="claude-opus-5-5",
        max_tokens=800,
        system=RULES,
        messages=[{"role": "user", "content": context + "\n" + question}],
    )
    for block in msg.content:
        text = getattr(block, "text", None)
        if text:
            return text
    return "The assistant did not return any text."

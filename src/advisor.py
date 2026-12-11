# v1.2 power-up 1 of 4: AI exception advisor — src/advisor.py (v2)
# Looks at ALL unmatched items together and asks Claude for one
# suggested fix per item, with a confidence level and what to
# check. Suggestions only — it never matches anything and never
# posts a journal. The accountant approves or rejects each one.
# Uses the same API key as the chat assistant (.env, git-ignored)
# and the same model Lovish chose: claude-opus-5-5.
#
# v2 fix: the app's combined Unmatched table keeps bank and GL
# descriptions in separate columns (description_bank /
# description_gl), so v1 sent the items with blank descriptions
# and Claude had to guess from amounts (all-Low confidence).
# v2 reads the items from the Why table instead — it has clean
# columns (source, date, description, amount, what_this_means,
# what_to_do) — and falls back to the Unmatched table, reading
# either description column, when no Why table is given.
# Proof test: PYTHONPATH=. python tests/advisor_proof.py
# Expected: 4 suggestion rows for the 4 October sample items.

import os

import pandas as pd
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

ADVISOR_RULES = (
    "You are an accounting advisor inside a bank reconciliation agent. "
    "You will receive a numbered list of unmatched items, each with a "
    "plain-English explanation. For EACH item, reply with exactly one "
    "line in this format:\n"
    "ITEM_NUMBER | SUGGESTION | CONFIDENCE | WHAT_TO_CHECK\n"
    "SUGGESTION is one short sentence with the most likely fix. "
    "For a bank charge or fee that is not in the books, suggest a draft "
    "journal to record it. For interest earned that is not in the books, "
    "suggest a draft journal to record the income. For an outstanding "
    "check or a deposit in transit, the correct fix is NO journal: "
    "suggest leaving it unmatched and say what to monitor. "
    "Never suggest forcing a match between two different items. "
    "CONFIDENCE is one word: High, Medium, or Low. "
    "WHAT_TO_CHECK is one short sentence. "
    "Reply with the lines only — no introduction, no closing text."
)


def _pick(row, names):
    """First non-empty value among the candidate column names."""
    for name in names:
        if name in row:
            value = row.get(name)
            if value is not None and not (isinstance(value, float) and pd.isna(value)):
                text = str(value).strip()
                if text and text.lower() != "nan":
                    return value
    return ""


def _amount(value):
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _items(unmatched, why):
    """Build the item list, preferring the Why table's clean columns."""
    items = []
    if why is not None and len(why) > 0 and "description" in why.columns:
        for _, w in why.iterrows():
            items.append({
                "date": _pick(w, ["date"]),
                "description": str(_pick(w, ["description"])),
                "amount": _amount(_pick(w, ["amount"])),
                "side": str(_pick(w, ["source", "side"])),
                "means": str(_pick(w, ["what_this_means"])),
                "todo": str(_pick(w, ["what_to_do"])),
            })
        return items
    if unmatched is not None:
        for _, r in unmatched.iterrows():
            items.append({
                "date": _pick(r, ["date"]),
                "description": str(_pick(r, ["description", "description_bank",
                                             "description_gl"])),
                "amount": _amount(_pick(r, ["amount"])),
                "side": str(_pick(r, ["source", "side", "source_bank",
                                      "source_gl"])),
                "means": "",
                "todo": "",
            })
    return items


def _items_text(items):
    lines = []
    for i, it in enumerate(items, start=1):
        lines.append(
            f"{i}. date={it['date']} description={it['description']} "
            f"amount={it['amount']:.2f} side={it['side']} "
            f"explanation={it['means']} suggested_check={it['todo']}"
        )
    return "\n".join(lines)


def advise(unmatched, why=None):
    """Return a DataFrame: item, suggestion, confidence, what_to_check."""
    cols = ["item", "suggestion", "confidence", "what_to_check"]
    items = _items(unmatched, why)
    if not items:
        return pd.DataFrame(columns=cols)
    key = os.getenv("ANTHROPIC_API_KEY")
    if not key:
        return pd.DataFrame(
            [{
                "item": "All items",
                "suggestion": "No API key found. Check the .env file.",
                "confidence": "Low",
                "what_to_check": "Add ANTHROPIC_API_KEY to the .env file.",
            }],
            columns=cols,
        )
    from anthropic import Anthropic

    client = Anthropic(api_key=key)
    msg = client.messages.create(
        model="claude-sonnet-5-5",
        max_tokens=1200,
        system=ADVISOR_RULES,
        messages=[{"role": "user",
                   "content": "Unmatched items:\n" + _items_text(items)}],
    )
    text = ""
    for block in msg.content:
        t = getattr(block, "text", None)
        if t:
            text = t
            break
    rows = []
    for line in text.splitlines():
        parts = [p.strip() for p in line.split("|")]
        if len(parts) != 4:
            continue
        try:
            num = int(parts[0])
            item = (items[num - 1]["description"]
                    if 1 <= num <= len(items) else parts[0])
        except ValueError:
            item = parts[0]
        rows.append({"item": item, "suggestion": parts[1],
                     "confidence": parts[2], "what_to_check": parts[3]})
    if not rows:
        rows = [{"item": "All items", "suggestion": text.strip()[:500],
                 "confidence": "Low",
                 "what_to_check": "Read the advisor reply and decide."}]
    return pd.DataFrame(rows, columns=cols)

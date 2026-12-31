"""Saved chats through the whole Mira app, with a made-up sign-in.

Needs Streamlit and an EMPTY test Postgres (see test_chat_history.py).
Mira's answers are faked, so no question is sent to Claude.
"""
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
AppTest = pytest.importorskip("streamlit.testing.v1").AppTest
TEST_URL = os.getenv("MIRA_TEST_DATABASE_URL", "")
pytestmark = pytest.mark.skipif(
    not TEST_URL, reason="set MIRA_TEST_DATABASE_URL to run")

from src import chat, chat_store as cs  # noqa: E402

AUTH = {"redirect_uri": "http://localhost:8501/oauth2callback",
        "cookie_secret": "test-only",
        "google": {"client_id": "x", "client_secret": "x",
                   "server_metadata_url": "https://accounts.example/x"}}


def person(number, name):
    return {"is_logged_in": True, "iss": "https://accounts.example",
            "sub": str(number), "name": name,
            "email": f"{name.lower()}@example.com"}


@pytest.fixture(autouse=True)
def setting(monkeypatch):
    monkeypatch.chdir(ROOT)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(chat, "ask_chat_with_tools",
                        lambda q, *_a, **_k: f"Reply to: {q}")
    cs.ChatStore(TEST_URL)._run(
        "DROP TABLE IF EXISTS mira_messages, mira_chats, mira_users, "
        "mira_usage")


def visit(who, database=None):
    """A new browser session on the whole app."""
    at = AppTest.from_file(os.path.join(ROOT, "src/app.py"),
                           default_timeout=120)
    at.secrets["auth"] = AUTH
    if database is not False:
        at.secrets["database"] = database or {"url": TEST_URL}
    if who:
        at.user = who
    at.run()
    ok(at)
    if not who:
        at.button(key="mira_demo_entry_btn").click().run()
        ok(at)
    return at


def ok(at):
    assert not at.exception, at.exception[0].value


def ask(at, text):
    if not at.session_state["panel_open"]:
        at.button(key="panel_open_btn").click().run()
    box = next(t for t in at.text_input if t.label == "Message")
    box.set_value(text)
    next(b for b in at.button if b.label == "Send").click().run()
    ok(at)


def said(at):
    return [m["text"] for m in at.session_state["panel_msgs"]]


def listed(at):
    return [b.key for b in at.button
            if (b.key or "").startswith("nav_btn_chat_")]


def captions(at):
    return " | ".join(c.value for c in at.caption)


def test_chat_comes_back_only_for_its_owner():
    ann = visit(person(1, "Ann"))
    ask(ann, "What is an outstanding check?")
    assert said(ann) == ["What is an outstanding check?",
                         "Reply to: What is an outstanding check?"]
    assert "isn't saved" not in captions(ann)
    again = visit(person(1, "Ann"))
    assert said(again) == said(ann) and len(listed(again)) == 1
    bob = visit(person(2, "Bob"))
    assert said(bob) == [] and listed(bob) == []


def test_new_open_and_delete_from_the_menu():
    at = visit(person(1, "Ann"))
    ask(at, "First")
    at.button(key="nav_btn_newchat").click().run()
    ask(at, "Second")
    assert len(listed(at)) == 2
    at.button(key=listed(at)[1]).click().run()
    assert said(at)[0] == "First"
    at.button(key="mira_delete_btn").click().run()
    at.button(key="mira_delete_yes").click().run()
    ok(at)
    assert said(at) == [] and len(listed(at)) == 1


def test_demo_visitor_chats_but_nothing_is_kept():
    at = visit(None)
    ask(at, "Just looking")
    assert len(said(at)) == 2 and listed(at) == []
    assert cs.ChatStore(TEST_URL)._run(
        "SELECT count(*) FROM mira_chats", fetch=True) == [(0,)]


@pytest.mark.parametrize("database, reason", [
    (False, "missing"), ({"url": "https://console.neon.tech"}, "bad_link"),
    ({"url": "postgresql://a:made-up@127.0.0.1:1/x"}, "unreachable")])
def test_wrong_setting_is_named_and_mira_still_answers(database, reason):
    at = visit(person(1, "Ann"), database)
    ask(at, "Hello")
    assert said(at) == ["Hello", "Reply to: Hello"]
    assert cs.REASONS[reason] in captions(at)
    assert "made-up" not in captions(at)

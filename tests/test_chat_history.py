"""Mira's saved chats: private to each person, and still there later.

The database tests need an EMPTY Postgres that may be wiped, never the
live one:

    MIRA_TEST_DATABASE_URL=postgresql://postgres@localhost/mira_test \\
        python -m pytest tests/test_chat_history.py

Without that setting only the tests that need no database run.
"""
import os
import sys
import types
from contextlib import nullcontext

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

try:
    import streamlit  # noqa: F401
except ImportError:
    _stub = types.ModuleType("streamlit")
    _stub.cache_resource = lambda **_k: (lambda f: f)
    sys.modules["streamlit"] = _stub

from src import chat_sidebar as sidebar  # noqa: E402
from src import chat_store as cs  # noqa: E402

TEST_URL = os.getenv("MIRA_TEST_DATABASE_URL", "")
needs_db = pytest.mark.skipif(
    not TEST_URL, reason="set MIRA_TEST_DATABASE_URL to run")
ANN = {"iss": "https://accounts.example", "sub": "1", "name": "Ann",
       "email": "ann@example.com"}
BOB = {"iss": "https://accounts.example", "sub": "2", "name": "Bob",
       "email": "bob@example.com"}
GOOD = "postgresql://user:made-up@db.example.com/mira?sslmode=require"


class Screen:
    """Just enough of Streamlit for the chat menu, one per visit."""

    def __init__(self, person=None, url=TEST_URL, secrets=None):
        self.session_state = {}
        self.secrets = (secrets if secrets is not None
                        else {"database": {"url": url}})
        self.sign_in(person)

    def sign_in(self, person):
        self.user = types.SimpleNamespace(
            is_logged_in=bool(person), get=(person or {}).get)

    def draw(self):
        """One pass of the script. Returns everything shown."""
        self.shown, self.buttons = [], {}
        sidebar.menu_chats()
        self.session_state.setdefault("panel_msgs", [])
        sidebar.panel_tools()
        sidebar.account_card()
        return " | ".join(self.shown)

    def click(self, key):
        call, args = self.buttons[key]
        call(*args)
        return self.draw()

    def chats(self):
        return [k for k in self.buttons if k.startswith("nav_btn_chat_")]

    def said(self):
        return [m["text"] for m in self.session_state["panel_msgs"]]

    # what chat_sidebar calls
    def button(self, label, key=None, on_click=None, args=(), **_k):
        self.buttons[key] = (on_click, args)
        self.shown.append(label)
        return False

    def caption(self, text):
        self.shown.append(text)

    warning = caption

    def markdown(self, *_a, **_k):
        pass

    def checkbox(self, *_a, **_k):
        return True

    def expander(self, *_a):
        return nullcontext()

    def columns(self, n):
        return [self] * n


@pytest.fixture
def visit(monkeypatch):
    """visit(person) starts a new browser session."""
    stores = {}
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(
        sidebar, "_store_for",
        lambda url, _v: stores.setdefault(url, cs.ChatStore(url)))

    def start(*args, **kwargs):
        screen = Screen(*args, **kwargs)
        monkeypatch.setattr(sidebar, "st", screen)
        screen.draw()
        return screen

    start.stores = stores
    start.back_to = lambda s: monkeypatch.setattr(sidebar, "st", s)
    return start


@pytest.fixture
def db():
    store = cs.ChatStore(TEST_URL)
    store._run("DROP TABLE IF EXISTS mira_messages, mira_chats, "
               "mira_users, mira_usage")
    yield cs.ChatStore(TEST_URL)


def talk(question, answer="An answer"):
    sidebar.add("user", question)
    sidebar.add("assistant", answer)


# --------------------------------------------------- the pasted link

@pytest.mark.parametrize("pasted", [
    GOOD, f"  {GOOD}\n", f"psql '{GOOD}'", f'psql "{GOOD}"', f"'{GOOD}'",
    f"DATABASE_URL={GOOD}", f"DATABASE_URL='{GOOD}'",
    GOOD.replace("postgresql://", "postgres://"),
    GOOD.replace("postgresql://", "postgresql+psycopg2://")])
def test_link_is_accepted_in_every_shape_people_paste(pasted):
    assert cs.read_url(pasted) == (GOOD, None)


@pytest.mark.parametrize("pasted, reason", [
    ("", "missing"), (None, "missing"),
    ("postgresql://...", "bad_link"),
    ("https://console.neon.tech/app", "bad_link"),
    ("db.example.com", "bad_link"),
    (GOOD.replace("made-up", "********"), "hidden_password")])
def test_a_wrong_link_gets_a_reason(pasted, reason):
    assert cs.read_url(pasted) == (None, reason)


@pytest.mark.parametrize("secrets", [
    {"database": {"url": GOOD}},
    {"connections": {"neon": {"url": GOOD}}},
    {"DATABASE_URL": GOOD}])
def test_link_is_found_where_people_put_it(visit, secrets, monkeypatch):
    monkeypatch.setattr(sidebar, "st", Screen(secrets=secrets))
    assert sidebar._database_url() == (GOOD, None)


def test_link_is_found_in_the_hosts_environment(visit, monkeypatch):
    monkeypatch.setattr(sidebar, "st", Screen(secrets={}))
    monkeypatch.setenv("DATABASE_URL", GOOD)
    assert sidebar._database_url() == (GOOD, None)


@pytest.mark.parametrize("text, state, reason", [
    ("password authentication failed for user", None, "password"),
    ("could not translate host name", None, "host"),
    ('database "x" does not exist', None, "no_database"),
    ("exceeded the compute time quota", None, "quota"),
    ("permission denied for schema public", "42501", "permission"),
    ("connection timeout expired", None, "unreachable"),
    ("server closed the connection", "57P01", "unreachable"),
    ("bad value", "22000", "other")])
def test_database_errors_become_plain_reasons(text, state, reason):
    err = Exception(text)
    err.sqlstate = state
    assert cs._reason(err) == reason


# -------------------------------------------- when saving is not on

def test_missing_link_says_why_and_chat_still_works(visit):
    s = visit(ANN, secrets={})
    talk("Hello")
    shown = s.draw()
    assert s.said() == ["Hello", "An answer"]
    assert "Saving isn't set up yet" in shown
    assert cs.REASONS["missing"] in shown


def test_dead_database_is_named_and_not_retried_on_every_click(
        visit, monkeypatch, capsys):
    tries = []

    class Refused(Exception):
        sqlstate = None

    fake = types.ModuleType("psycopg")
    fake.Error = fake.OperationalError = fake.InterfaceError = Refused

    def connect(*_a, **_k):
        tries.append(1)
        raise Refused("password authentication failed at secret-host")

    fake.connect = connect
    monkeypatch.setitem(sys.modules, "psycopg", fake)
    s = visit(ANN, url=GOOD)
    talk("Hello")
    shown = s.draw()
    assert s.said() == ["Hello", "An answer"]
    assert "isn't saved right now" in shown
    assert cs.REASONS["password"] in shown
    assert len(tries) == 1
    logged = capsys.readouterr().out
    assert cs.REASONS["password"] in logged
    for secret in ("made-up", "db.example.com", "secret-host"):
        assert secret not in shown + logged


def test_missing_driver_does_not_crash_the_app(visit, monkeypatch):
    monkeypatch.setitem(sys.modules, "psycopg", None)
    s = visit(ANN, url=GOOD)
    talk("Hello")
    assert cs.REASONS["driver"] in s.draw()


# ------------------------------------------------- with a database

@needs_db
def test_chat_is_there_after_refresh_and_on_a_second_device(db, visit):
    visit(ANN)
    talk("What is a deposit in transit?")
    again = visit(ANN)
    assert again.said() == ["What is a deposit in transit?", "An answer"]
    talk("And an outstanding check?")
    assert len(visit(ANN).said()) == 4
    assert len(again.chats()) == 1


@needs_db
def test_chat_survives_an_app_restart(db, visit):
    visit(ANN)
    talk("Before the restart")
    visit.stores.clear()
    assert visit(ANN).said() == ["Before the restart", "An answer"]


@needs_db
def test_another_person_sees_and_changes_nothing(db, visit):
    ann = visit(ANN)
    talk("Ann's client")
    ann.draw()
    chat = ann.session_state["mira_chat_id"]
    bob = visit(BOB)
    assert bob.said() == [] and bob.chats() == []
    sidebar._open_chat(chat)
    assert bob.said() == []
    bob.session_state["mira_chat_id"] = chat
    sidebar._delete_open_chat()
    sidebar._delete_everything()
    ann_key, bob_key = (f"{p['iss']}|{p['sub']}" for p in (ANN, BOB))
    assert db.add_message(bob_key, chat, "user", "x") is False
    assert db.messages(bob_key, chat) == []
    assert len(db.messages(ann_key, chat)) == 2


@needs_db
def test_same_email_but_another_account_is_another_person(db, visit):
    visit(ANN)
    talk("Private")
    assert visit({**BOB, "email": ANN["email"]}).said() == []


@needs_db
def test_switching_person_in_one_tab_carries_nothing_over(db, visit):
    s = visit(ANN)
    talk("Ann's client")
    s.sign_in(BOB)
    s.draw()
    assert s.said() == [] and s.chats() == []
    s.sign_in(None)
    s.draw()
    assert s.said() == []


@needs_db
def test_demo_visitor_is_never_saved(db, visit):
    s = visit(None)
    talk("Just looking")
    s.draw()
    assert s.said() == ["Just looking", "An answer"]
    assert db._run("SELECT count(*) FROM mira_users", fetch=True) == [(0,)]
    assert db._run("SELECT count(*) FROM mira_chats", fetch=True) == [(0,)]
    assert visit(None).said() == []


@needs_db
def test_dropped_connection_saves_each_message_once(db, visit):
    visit(ANN)
    talk("One")
    db._run("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE pid <> pg_backend_pid() "
            "AND datname = current_database()")
    talk("Two")
    assert visit(ANN).said() == ["One", "An answer", "Two", "An answer"]


@needs_db
def test_messages_missed_during_an_outage_are_saved_later(
        db, visit, monkeypatch):
    s = visit(ANN)
    talk("One")
    real = cs.ChatStore._run

    def down(*_a, **_k):
        raise cs.StoreError("unreachable")

    monkeypatch.setattr(cs.ChatStore, "_run", down)
    talk("Two")
    assert "isn't saved right now" in s.draw()
    monkeypatch.setattr(cs.ChatStore, "_run", real)
    assert "isn't" not in s.draw()
    assert visit(ANN).said() == ["One", "An answer", "Two", "An answer"]


@needs_db
def test_deleted_chat_stays_deleted_in_another_tab(db, visit):
    first = visit(ANN)
    talk("Delete me")
    second = visit(ANN)
    second.click("mira_delete_btn")
    second.click("mira_delete_yes")
    assert second.said() == [] and second.chats() == []
    visit.back_to(first)
    talk("Something new")
    assert visit(ANN).said() == ["Something new", "An answer"]


@needs_db
def test_failed_delete_is_not_shown_as_done(db, visit, monkeypatch):
    s = visit(ANN)
    talk("Still here")
    s.draw()

    def down(*_a, **_k):
        raise cs.StoreError("unreachable")

    monkeypatch.setattr(cs.ChatStore, "_run", down)
    s.click("mira_delete_btn")
    assert "was not deleted" in s.click("mira_delete_yes")
    assert s.said() == ["Still here", "An answer"]


@needs_db
def test_delete_all_removes_the_text_from_the_database(db, visit):
    s = visit(ANN)
    talk("One")
    s.click("nav_btn_newchat")
    talk("Two")
    s.draw()
    assert len(s.chats()) == 2
    s.click("mira_delete_all")
    assert s.chats() == []
    assert db._run("SELECT count(*) FROM mira_messages",
                   fetch=True) == [(0,)]


@needs_db
def test_old_chat_is_listed_but_not_reopened_by_itself(db, visit):
    visit(ANN)
    talk("Last month's client")
    db._run("UPDATE mira_chats SET updated_at = now() - interval '2 days'")
    s = visit(ANN)
    assert s.said() == [] and len(s.chats()) == 1
    s.click(s.chats()[0])
    assert s.said() == ["Last month's client", "An answer"]


@needs_db
def test_new_chat_stays_empty_and_starts_a_second_one(db, visit):
    s = visit(ANN)
    talk("One")
    s.click("nav_btn_newchat")
    assert s.said() == []
    talk("Two")
    s.draw()
    assert len(s.chats()) == 2


@needs_db
def test_table_setup_is_tried_again_after_it_fails(db, monkeypatch):
    good = cs._SCHEMA
    monkeypatch.setattr(cs, "_SCHEMA", "SELECT no_such_column")
    monkeypatch.setattr(cs, "RETRY_AFTER", 0)
    with pytest.raises(cs.StoreError):
        db.touch_user("x")
    monkeypatch.setattr(cs, "_SCHEMA", good)
    db.touch_user("x")


@needs_db
def test_tables_are_made_again_in_a_reset_database(db, visit):
    visit(ANN)
    talk("Before")
    db._run("DROP TABLE mira_messages, mira_chats, mira_users, mira_usage")
    visit(ANN)
    talk("After")
    assert visit(ANN).said() == ["After", "An answer"]


@needs_db
def test_odd_text_comes_back_whole(db, visit):
    visit(ANN)
    text = "50% off'; DROP TABLE mira_chats; -- ₹ नमस्ते\n$1 %s"
    talk(text)
    assert visit(ANN).said()[0] == text


@needs_db
def test_daily_limit_counts_in_the_database(db):
    assert [db.use_one("demo", 2) for _ in range(3)] == [True, True, False]

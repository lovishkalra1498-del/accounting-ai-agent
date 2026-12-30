"""v96 - Mira's memory: chats saved per signed-in user, in Postgres.

Secrets (Streamlit > Settings > Secrets, never in this repo):

    [database]
    url = "postgresql://..."     # Neon's connection string

Rules this file keeps
---------------------
- Every query that touches a chat also names the user. A chat id
  alone never opens, changes or deletes anything.
- The user key is the provider's issuer + subject, never the email.
  An email can be changed or reused; issuer + subject cannot.
- Ids are made here and inserts ignore repeats, so the one retry
  after a dropped connection can never save a message twice. (Neon
  sleeps when idle, so a dropped connection is normal.)
- Nothing here imports streamlit, and errors are raised as
  StoreError. The screen code decides what to tell the user.
- Only the chat text is saved. Attached files are not.
"""

import threading
import uuid

_SCHEMA = """
CREATE TABLE IF NOT EXISTS mira_users (
    id TEXT PRIMARY KEY,
    email TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS mira_chats (
    id UUID PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES mira_users(id) ON DELETE CASCADE,
    title TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS mira_chats_by_user
    ON mira_chats (user_id, updated_at DESC);
CREATE TABLE IF NOT EXISTS mira_messages (
    id UUID PRIMARY KEY,
    chat_id UUID NOT NULL REFERENCES mira_chats(id) ON DELETE CASCADE,
    seq BIGINT GENERATED ALWAYS AS IDENTITY,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    body TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS mira_messages_by_chat
    ON mira_messages (chat_id, seq);
CREATE TABLE IF NOT EXISTS mira_usage (
    who TEXT NOT NULL,
    day DATE NOT NULL,
    used INTEGER NOT NULL,
    PRIMARY KEY (who, day));
"""

MAX_BODY = 100_000


class StoreError(Exception):
    """The database could not be reached or refused the request."""


def make_title(text):
    line = " ".join(str(text or "").split())
    if not line:
        return "New chat"
    return line if len(line) <= 42 else line[:41].rstrip() + "…"


def _clean(text):
    # Postgres text cannot hold a NUL character.
    return str(text or "").replace("\x00", "")[:MAX_BODY]


class ChatStore:
    def __init__(self, url):
        self._url = url
        self._lock = threading.Lock()
        self._conn = None
        self._ready = False

    def _connect(self):
        import psycopg

        # prepare_threshold=None: Neon's pooled address does not
        # keep prepared statements between transactions.
        self._conn = psycopg.connect(
            self._url, autocommit=True, connect_timeout=10,
            prepare_threshold=None, application_name="mira")
        if not self._ready:
            self._conn.execute(_SCHEMA)
            self._ready = True

    def _drop(self):
        try:
            if self._conn is not None:
                self._conn.close()
        except Exception:
            pass
        self._conn = None

    def _run(self, sql, params=(), fetch=False):
        """Run one statement. Returns rows, or the row count."""
        import psycopg

        with self._lock:
            for attempt in (1, 2):
                try:
                    if self._conn is None or self._conn.closed:
                        self._connect()
                    cur = self._conn.execute(sql, params)
                    return cur.fetchall() if fetch else cur.rowcount
                except (psycopg.OperationalError,
                        psycopg.InterfaceError) as err:
                    self._drop()
                    if attempt == 2:
                        # The raw error can name the host, so only
                        # its type travels up.
                        raise StoreError(type(err).__name__) from None
                except psycopg.Error as err:
                    raise StoreError(type(err).__name__) from None

    # --- people -----------------------------------------------------
    def touch_user(self, user, email="", name=""):
        self._run(
            "INSERT INTO mira_users (id, email, name) VALUES (%s,%s,%s) "
            "ON CONFLICT (id) DO UPDATE SET email = EXCLUDED.email, "
            "name = EXCLUDED.name, last_seen = now()",
            (user, _clean(email), _clean(name)))

    # --- chats ------------------------------------------------------
    def new_chat(self, user, title):
        chat = str(uuid.uuid4())
        self._run(
            "INSERT INTO mira_chats (id, user_id, title) "
            "VALUES (%s,%s,%s) ON CONFLICT (id) DO NOTHING",
            (chat, user, _clean(title)))
        return chat

    def add_message(self, user, chat, role, body):
        """Save one message. False if this user has no such chat."""
        message = str(uuid.uuid4())
        rows = self._run(
            "WITH own AS (UPDATE mira_chats SET updated_at = now() "
            "WHERE id = %s AND user_id = %s RETURNING id), "
            "put AS (INSERT INTO mira_messages (id, chat_id, role, body) "
            "SELECT %s, id, %s, %s FROM own ON CONFLICT (id) DO NOTHING) "
            "SELECT id FROM own",
            (chat, user, message, role, _clean(body)), fetch=True)
        return bool(rows)

    def recent_chats(self, user, limit=15):
        rows = self._run(
            "SELECT id::text, title FROM mira_chats WHERE user_id = %s "
            "ORDER BY updated_at DESC LIMIT %s", (user, limit), fetch=True)
        return [{"id": r[0], "title": r[1]} for r in rows]

    def messages(self, user, chat):
        rows = self._run(
            "SELECT m.role, m.body FROM mira_messages m "
            "JOIN mira_chats c ON c.id = m.chat_id "
            "WHERE c.id = %s AND c.user_id = %s ORDER BY m.seq",
            (chat, user), fetch=True)
        return [{"role": r[0], "text": r[1]} for r in rows]

    def delete_chat(self, user, chat):
        return self._run(
            "DELETE FROM mira_chats WHERE id = %s AND user_id = %s",
            (chat, user)) > 0

    def delete_all_chats(self, user):
        return self._run(
            "DELETE FROM mira_chats WHERE user_id = %s", (user,))

    # --- daily limit ------------------------------------------------
    def use_one(self, who, limit):
        """Count one question today. False once the limit is reached.

        One statement, so two tabs cannot both take the last one.
        """
        if limit < 1:
            return False
        rows = self._run(
            "INSERT INTO mira_usage AS u (who, day, used) "
            "VALUES (%s, (now() AT TIME ZONE 'UTC')::date, 1) "
            "ON CONFLICT (who, day) DO UPDATE SET used = u.used + 1 "
            "WHERE u.used < %s RETURNING u.used", (who, limit), fetch=True)
        return bool(rows)

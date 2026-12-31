"""v96 - Mira's memory: chats saved per signed-in user, in Postgres.

Secrets (Streamlit > Settings > Secrets, never in this repo):

    [database]
    url = "postgresql://..."     # Neon's connection string

On another host (Render), set DATABASE_URL in its environment
settings instead. read_url() below also accepts the other shapes
people paste, such as Neon's "psql '...'" command.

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
- Every failure carries a short reason (REASONS), so a wrong
  setting is named on screen instead of failing in silence. The raw
  error can hold the host name, so it never leaves this file.
- After a failed connection, new tries wait RETRY_AFTER seconds.
  Otherwise every click in the app would hang on a dead database.
- Only the chat text is saved. Attached files are not.
"""

import re
import threading
import time
import uuid

# Two servers starting at once must not both create the tables; the
# lock ends by itself with this one statement.
_SCHEMA = """
SELECT pg_advisory_xact_lock(7303014);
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
RETRY_AFTER = 20

REASONS = {
    "missing": "no database link has been added in the app's settings",
    "bad_link": "the database link in the app's settings is not a "
                "full postgresql:// link",
    "hidden_password": "the database link was copied with its "
                       "password hidden (****)",
    "driver": "the psycopg package is not installed",
    "password": "the database refused the user name or password",
    "host": "the database address in the link was not found",
    "no_database": "the database named in the link does not exist",
    "permission": "the database user may not create or change tables",
    "quota": "the database is over its plan limit or switched off",
    "unreachable": "the database did not answer",
    "other": "the database refused the request",
}


class StoreError(Exception):
    """The database could not be reached or refused the request."""

    def __init__(self, reason="other"):
        super().__init__(reason)
        self.reason = reason if reason in REASONS else "other"


def read_url(raw):
    """Clean up a pasted database link: (url, None) or (None, reason).

    Neon's Connect box offers the link inside a psql command and
    inside code samples, so those shapes are accepted too.
    """
    text = str(raw or "").strip()
    if not text:
        return None, "missing"
    text = re.sub(r"^(DATABASE_URL|PGURL)\s*=\s*", "", text)
    text = re.sub(r"^psql\s+", "", text).strip().strip("'\"").strip()
    text = re.sub(r"^postgres(ql)?(\+\w+)?://", "postgresql://", text)
    if (not re.match(r"^postgresql://[^\s@/]+@[^\s/@]+/[^\s/]+$", text)
            or "..." in text):
        return None, "bad_link"
    if re.match(r"^postgresql://[^@]*:\*+@", text):
        return None, "hidden_password"
    return text, None


def _reason(err):
    """Turn a database error into one of REASONS."""
    state = getattr(err, "sqlstate", None) or ""
    text = str(err).lower()
    if state == "42501" or "permission denied" in text:
        return "permission"
    if "quota" in text or "endpoint is disabled" in text:
        return "quota"
    if state.startswith("28") or "authentication failed" in text:
        return "password"
    if state == "3D000" or re.search(
            r'database "[^"]*" does not exist', text):
        return "no_database"
    if ("could not translate host" in text or "failed to resolve" in text
            or "name or service not known" in text
            or "endpoint id" in text
            or "endpoint could not be found" in text):
        return "host"
    if state and not state.startswith(("08", "53", "57")):
        return "other"
    return "unreachable"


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
        self._down_until = 0.0
        self._down_reason = "unreachable"

    def _connect(self):
        """Open the connection, or raise StoreError with the reason."""
        if time.monotonic() < self._down_until:
            raise StoreError(self._down_reason)
        try:
            import psycopg
        except ImportError:
            raise StoreError("driver") from None
        extra = {}
        local = re.search(r"@(localhost|127\.0\.0\.1)[:/]", self._url)
        if "sslmode=" not in self._url and not local:
            extra["sslmode"] = "require"
        try:
            # prepare_threshold=None: Neon's pooled address does not
            # keep prepared statements between transactions.
            self._conn = psycopg.connect(
                self._url, autocommit=True, connect_timeout=10,
                prepare_threshold=None, application_name="mira",
                keepalives_idle=30, tcp_user_timeout=15000, **extra)
            if not self._ready:
                self._conn.execute(_SCHEMA)
                self._ready = True
        except psycopg.Error as err:
            self._drop()
            self._down_reason = _reason(err)
            self._down_until = time.monotonic() + RETRY_AFTER
            raise StoreError(self._down_reason) from None

    def _drop(self):
        try:
            if self._conn is not None:
                self._conn.close()
        except Exception:
            pass
        self._conn = None

    def _run(self, sql, params=(), fetch=False):
        """Run one statement. Returns rows, or the row count."""
        with self._lock:
            for attempt in (1, 2):
                if self._conn is None or self._conn.closed:
                    self._connect()
                import psycopg

                try:
                    cur = self._conn.execute(sql, params)
                    return cur.fetchall() if fetch else cur.rowcount
                except (psycopg.OperationalError,
                        psycopg.InterfaceError) as err:
                    # Usually Neon went to sleep: connect again, once.
                    self._drop()
                    if attempt == 2:
                        raise StoreError(_reason(err)) from None
                except psycopg.Error as err:
                    if err.sqlstate == "42P01" and attempt == 1:
                        # The tables are gone (a reset database):
                        # connecting again makes new ones.
                        self._drop()
                        self._ready = False
                        continue
                    raise StoreError(_reason(err)) from None

    # --- people -----------------------------------------------------
    def touch_user(self, user, email="", name=""):
        self._run(
            "INSERT INTO mira_users (id, email, name) VALUES (%s,%s,%s) "
            "ON CONFLICT (id) DO UPDATE SET email = EXCLUDED.email, "
            "name = EXCLUDED.name, last_seen = now()",
            (user, _clean(email), _clean(name)))

    # --- chats ------------------------------------------------------
    def new_chat(self, user, title, chat=None):
        chat = chat or str(uuid.uuid4())
        self._run(
            "INSERT INTO mira_chats (id, user_id, title) "
            "VALUES (%s,%s,%s) ON CONFLICT (id) DO NOTHING",
            (chat, user, _clean(title)))
        return chat

    def add_message(self, user, chat, role, body, message=None):
        """Save one message. False if this user has no such chat.

        Sending the same message id again changes nothing.
        """
        message = message or str(uuid.uuid4())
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
            "SELECT c.id::text, c.title FROM mira_chats c "
            "WHERE c.user_id = %s AND EXISTS "
            "(SELECT 1 FROM mira_messages m WHERE m.chat_id = c.id) "
            "ORDER BY c.updated_at DESC LIMIT %s",
            (user, limit), fetch=True)
        return [{"id": r[0], "title": r[1]} for r in rows]

    def latest_chat(self, user, hours=12):
        """The chat this user was in lately, or None."""
        rows = self._run(
            "SELECT id::text FROM mira_chats WHERE user_id = %s "
            "AND updated_at > now() - %s * interval '1 hour' "
            "ORDER BY updated_at DESC LIMIT 1",
            (user, hours), fetch=True)
        return rows[0][0] if rows else None

    def messages(self, user, chat):
        rows = self._run(
            "SELECT m.id::text, m.role, m.body FROM mira_messages m "
            "JOIN mira_chats c ON c.id = m.chat_id "
            "WHERE c.id = %s AND c.user_id = %s ORDER BY m.seq",
            (chat, user), fetch=True)
        return [{"id": r[0], "role": r[1], "text": r[2], "saved": True}
                for r in rows]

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

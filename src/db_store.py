"""v96 - Neon (Postgres) key-value storage for Mira.

Why this exists
---------------
Until v95 every byte of Mira's working data lived in
st.session_state (gone when the session ends) or in CSV
downloads the firm keeps by hand. This module is the first
real persistence layer: a tiny JSON key-value store backed
by a Neon Postgres database, keyed by the signed-in user's
email, so a user's data can survive across sessions.

Configuration (first match wins)
--------------------------------
1. Streamlit Secrets:  [neon] database_url = "..."
2. Streamlit Secrets:  DATABASE_URL = "..."   (top level)
3. Environment variable DATABASE_URL (local runs / Render).

Graceful degradation is the contract
-------------------------------------
If nothing is configured, the driver is missing, or Neon is
unreachable, NOTHING in this module raises:
- available() returns False,
- load_json() returns None,
- save_json() returns False.
Callers (today: the Client Portal) then behave exactly as
the pre-v96 app did - session-only. A database outage must
never take Mira down.

Shape
-----
One table, created on first use:

    mira_kv (
        user_email TEXT,
        store_key  TEXT,
        payload    TEXT,           -- JSON text
        updated_at TIMESTAMPTZ DEFAULT now(),
        PRIMARY KEY (user_email, store_key)
    )

Emails are normalised (strip + lower) before use as keys.
Connections are short-lived (one per call) with a 5-second
connect timeout - Streamlit reruns are frequent and Neon
scales to zero, so pooling would buy nothing here.
"""

import json
import os

_CONNECT_TIMEOUT_SECONDS = 5

_CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS mira_kv (
    user_email TEXT,
    store_key TEXT,
    payload TEXT,
    updated_at TIMESTAMPTZ DEFAULT now(),
    PRIMARY KEY (user_email, store_key)
)
"""

_SELECT_SQL = (
    "SELECT payload FROM mira_kv "
    "WHERE user_email = %s AND store_key = %s"
)

_UPSERT_SQL = """
INSERT INTO mira_kv (user_email, store_key, payload, updated_at)
VALUES (%s, %s, %s, now())
ON CONFLICT (user_email, store_key)
DO UPDATE SET payload = EXCLUDED.payload, updated_at = now()
"""


def _connection_string():
    """Return the configured Neon connection string, or None.

    Every secrets access is wrapped: touching st.secrets with
    no secrets file raises, and this module must never raise.
    """
    try:
        import streamlit as st
        try:
            if "neon" in st.secrets:
                block = st.secrets["neon"]
                try:
                    url = block["database_url"]
                except Exception:
                    url = None
                if url:
                    return str(url)
        except Exception:
            pass
        try:
            if "DATABASE_URL" in st.secrets:
                url = st.secrets["DATABASE_URL"]
                if url:
                    return str(url)
        except Exception:
            pass
    except Exception:
        pass
    url = os.environ.get("DATABASE_URL")
    return url or None


def _connect(dsn):
    """Open one psycopg (v3) connection. Isolated as its own
    function so tests can monkeypatch it with a fake."""
    import psycopg

    return psycopg.connect(dsn, connect_timeout=_CONNECT_TIMEOUT_SECONDS)


def available():
    """True when a connection string is configured AND the
    psycopg driver is importable. Does not open a connection
    (this runs on every portal render; Neon reachability is
    proven by the load/save calls themselves, which fail
    soft)."""
    if not _connection_string():
        return False
    try:
        import psycopg  # noqa: F401
    except Exception:
        return False
    return True


def _normalise_email(user_email):
    return (user_email or "").strip().lower()


def load_json(user_email, store_key):
    """Return the stored dict for (user_email, store_key),
    or None when unconfigured, unreachable, absent, or the
    payload is not a JSON object. Never raises."""
    dsn = _connection_string()
    email = _normalise_email(user_email)
    if not dsn or not email or not store_key:
        return None
    try:
        with _connect(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(_CREATE_TABLE_SQL)
                cur.execute(_SELECT_SQL, (email, store_key))
                row = cur.fetchone()
        if not row:
            return None
        data = json.loads(row[0])
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def save_json(user_email, store_key, obj):
    """Upsert `obj` (a JSON-serialisable dict) under
    (user_email, store_key). Returns True on success, False
    on any failure. Never raises."""
    dsn = _connection_string()
    email = _normalise_email(user_email)
    if not dsn or not email or not store_key:
        return False
    try:
        payload = json.dumps(obj)
    except Exception:
        return False
    try:
        with _connect(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(_CREATE_TABLE_SQL)
                cur.execute(_UPSERT_SQL, (email, store_key, payload))
            conn.commit()
        return True
    except Exception:
        return False

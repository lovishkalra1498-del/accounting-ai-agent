# --- v89: Client Portal -----------------------------------
# STAGING BUILD - demo only. This module is NOT live.
# (v88 is the live version; v89 is staged for review.)
#
# v89 change - DESIGN ONLY. The render layer is simplified:
# a one-line security banner with the full note behind a
# collapsed expander, a clean header (client, period, one
# outstanding-count line), the request list as one tidy
# table with a status label per item, questions grouped in
# one block per view, and the audit log + CSV records moved
# behind a collapsed "Records" expander in the firm view.
# The data layer, CSV formats, fences, audit log and
# maker-checker rules below are IDENTICAL to v88 - only
# presentation changed.
#
# Purpose: one place where a client uploads the documents
# the firm asked for and answers the firm's questions -
# the web client channel that replaces the dropped
# WhatsApp route (gap #3 vs Double, Dec 25, 2026).
#
# v88 change - TWO-WAY questions. In v87 questions flowed
# one way only: the firm asked, the client answered. Now
# every question carries a direction (asked_by: Firm or
# Client). The client can ask the firm a question from the
# Client view ("Ask your firm a question"); it lands in
# the Firm view under "Questions from this client", the
# firm answers there, and the answer shows in the client's
# "Your questions" list. Firm-asked questions work exactly
# as in v87. Every ask and every answer is written to the
# audit log with the correct actor, as before.
#
# Controls, built to a firm-grade standard:
# 1. Immutable audit log. Every portal action - document
#    requested, file uploaded, question asked, answer
#    given, status changed, item reviewed, item removed -
#    is appended to an audit log with a timestamp and the
#    actor (Firm / Client / System). The data layer exposes
#    append and read only: there is no function that edits
#    or deletes an audit entry, and the UI offers none.
# 2. Maker-checker. A client action can only move an item
#    to "Received". Only the firm side can move an item to
#    "Reviewed". The rule is enforced in the data layer
#    (portal_set_status), not just hidden in the UI, so no
#    caller can bypass it.
# 3. Data security in writing. The security note in
#    PORTAL_SECURITY_NOTE is shown on the page itself, in
#    both views, and states honestly what this staging
#    build does with data (see "Demo simplifications").
# 4. Per-client configuration. Every client has its own
#    request checklist: items are added and removed per
#    client, each item carries its own due date, and the
#    firm view opens with a per-client outstanding
#    summary. DEFAULT_REQUEST_TEMPLATE is only a starting
#    point copied into a new client's list.
# 5. Ownership clarity. Every open item shows who owes the
#    next step - Client or Firm - and items past their due
#    date that are not yet Reviewed are flagged Overdue.
#
# Fences (unchanged from the rest of Mira):
# - Uploads stay inside this app. Nothing is emailed,
#   posted, sent or written anywhere outside the session.
# - No QuickBooks reads or writes from this page.
# - AI drafts, the accountant decides: this page records
#   and tracks; it approves nothing on its own.
#
# Demo simplifications (deliberate, staging only):
# - NO real authentication. A view toggle stands in for
#   separate firm / client logins. Do not use this build
#   with real clients.
# - Uploaded file bytes live in session state only. They
#   are gone when the session ends; the CSV export below
#   carries the records (clients, requests, questions,
#   audit log) but not the file bytes. The firm downloads
#   each file from the firm view while the session is
#   alive if it needs a copy.
# - Persistence follows Mira's existing pattern: session
#   state + CSV download / restore. No Google Sheets
#   ledger, no external database, no server storage.
#
# v96 change - OPTIONAL NEON PERSISTENCE. When a user is
# signed in (real Google login, see src/auth_gate.py) AND a
# Neon database is configured (see src/db_store.py), the
# portal state - clients, requests, questions, audit log -
# is loaded from Neon on the first portal render of the
# session and saved back whenever it changes, keyed by the
# signed-in email under store_key "client_portal". Uploaded
# file BYTES still live in session state only (same fence
# as the CSV pattern); a restored request whose file is not
# in this session shows the existing "recorded in an
# earlier session" caption. When nobody is signed in or no
# database is configured, behaviour is EXACTLY as before:
# session state + CSV download / restore, unchanged.
#
# Integration: app.py routes here with
#     elif _page == "Client Portal":
#         from src.client_portal import render_client_portal
#         render_client_portal(st, pd)
# (see README.md in this staging folder).

import csv
import io
from datetime import date, datetime

# --- status vocabulary (single source of truth) -----------
STATUS_REQUESTED = "Requested"
STATUS_RECEIVED = "Received"
STATUS_REVIEWED = "Reviewed"
STATUSES = (STATUS_REQUESTED, STATUS_RECEIVED, STATUS_REVIEWED)

# Display labels: "Received" is always shown as awaiting
# review, so nobody can mistake a client submission for a
# firm acceptance (maker-checker, in the wording too).
STATUS_LABELS = {
    STATUS_REQUESTED: "Requested",
    STATUS_RECEIVED: "Received - awaiting review",
    STATUS_REVIEWED: "Reviewed",
}

ACTOR_FIRM = "Firm"
ACTOR_CLIENT = "Client"
ACTOR_SYSTEM = "System"

Q_OPEN = "Open"
Q_ANSWERED = "Answered"

# Starting checklist copied into each NEW client's list.
# From there the list is that client's own: the firm adds
# and removes items per client (per-client configuration).
DEFAULT_REQUEST_TEMPLATE = [
    ("Bank statements - all business accounts", 7),
    ("Credit card statements", 7),
    ("Payroll register for the period", 10),
    ("Receipts and supplier invoices", 10),
    ("Sales records / POS summary for the period", 10),
    ("Loan and lease statements", 14),
    ("Prior-month financial reports (P&L and Balance Sheet)", 14),
]

PORTAL_SECURITY_NOTE = (
    "Confidentiality and security: this portal exists for "
    "one purpose - collecting the documents and answers "
    "your accounting firm needs to do your accounting "
    "work. Anything you upload here is used only for that "
    "work. Nothing on this page is emailed, posted or "
    "sent anywhere automatically, and nothing is final "
    "until the firm has reviewed it.\n\n"
    "Staging notice: this is a demonstration build. It "
    "has no client login yet and keeps uploads only for "
    "the length of this session, so please do not upload "
    "real sensitive documents to this demo."
)

# v89: the one-line banner shown at the top of the page.
# The full note above stays available behind a collapsed
# expander ("Full confidentiality and security note").
PORTAL_SECURITY_BANNER = (
    "Confidentiality and security: anything provided here "
    "is used only for your accounting work, and nothing "
    "is sent anywhere automatically."
)


# ==========================================================
# Data layer. Pure Python over a plain dict (in the app the
# dict is st.session_state). No streamlit import here, so
# every rule below is unit-testable offline.
# ==========================================================

def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def portal_init(S):
    """Create the portal's state keys if they are missing."""
    S.setdefault("portal_clients", [])
    S.setdefault("portal_requests", [])
    S.setdefault("portal_questions", [])
    S.setdefault("portal_audit", [])
    S.setdefault("portal_files", {})  # file_id -> dict(name, bytes)
    S.setdefault("portal_seq", {"client": 0, "req": 0, "q": 0, "file": 0})
    return S


def _next_id(S, kind, prefix):
    S["portal_seq"][kind] += 1
    return "%s-%03d" % (prefix, S["portal_seq"][kind])


# --- audit log: append and read ONLY ----------------------
# There is deliberately no edit, update or delete function
# for audit entries anywhere in this module.

def portal_log(S, actor, client_name, action, detail, ts=None):
    entry = {
        "timestamp": ts or _now(),
        "actor": actor,
        "client": client_name,
        "action": action,
        "detail": detail,
    }
    S["portal_audit"].append(entry)
    return entry


def portal_audit_for(S, client_id=None):
    """Read the audit log (all clients, or one client's)."""
    if client_id is None:
        return list(S["portal_audit"])
    name = portal_client_name(S, client_id)
    return [e for e in S["portal_audit"] if e["client"] == name]


# --- clients ----------------------------------------------

def portal_client_name(S, client_id):
    for c in S["portal_clients"]:
        if c["client_id"] == client_id:
            return c["name"]
    return "(unknown client)"


def portal_add_client(S, name, contact_name="", period_label="",
                      with_template=True, actor=ACTOR_FIRM, ts=None):
    """Add a client and (optionally) seed its own checklist
    from the template. Returns the new client_id."""
    client_id = _next_id(S, "client", "C")
    S["portal_clients"].append({
        "client_id": client_id,
        "name": name,
        "contact_name": contact_name,
        "period_label": period_label,
        "created_on": (ts or _now())[:10],
    })
    portal_log(S, actor, name, "Client added",
               "Client record created%s." %
               (" with the standard request checklist"
                if with_template else ""), ts=ts)
    if with_template:
        today = date.today()
        for item, due_in_days in DEFAULT_REQUEST_TEMPLATE:
            due = today.fromordinal(today.toordinal() + due_in_days)
            portal_add_request(S, client_id, item, due.isoformat(),
                               actor=actor, ts=ts, log=False)
        portal_log(S, actor, name, "Checklist created",
                   "%d standard items added to this client's "
                   "request list." % len(DEFAULT_REQUEST_TEMPLATE),
                   ts=ts)
    return client_id


# --- document requests ------------------------------------

def portal_add_request(S, client_id, item, due_date,
                       actor=ACTOR_FIRM, ts=None, log=True):
    req_id = _next_id(S, "req", "R")
    req = {
        "req_id": req_id,
        "client_id": client_id,
        "item": item,
        "due_date": due_date,
        "status": STATUS_REQUESTED,
        "requested_on": (ts or _now())[:10],
        "received_on": "",
        "reviewed_on": "",
        "file_name": "",
        "file_id": "",
    }
    S["portal_requests"].append(req)
    if log:
        portal_log(S, actor, portal_client_name(S, client_id),
                   "Document requested",
                   "'%s' requested, due %s." % (item, due_date),
                   ts=ts)
    return req_id


def portal_remove_request(S, req_id, actor=ACTOR_FIRM, ts=None):
    """Remove a request item from a client's list. The
    removal itself is written to the audit log, so the
    record of the item having existed is never lost."""
    req = portal_get_request(S, req_id)
    if req is None:
        return False
    S["portal_requests"] = [
        r for r in S["portal_requests"] if r["req_id"] != req_id]
    portal_log(S, actor, portal_client_name(S, req["client_id"]),
               "Request item removed",
               "'%s' (status was %s) removed from the "
               "client's list." % (req["item"], req["status"]),
               ts=ts)
    return True


def portal_get_request(S, req_id):
    for r in S["portal_requests"]:
        if r["req_id"] == req_id:
            return r
    return None


def portal_requests_for(S, client_id):
    return [r for r in S["portal_requests"]
            if r["client_id"] == client_id]


def portal_set_status(S, req_id, new_status, actor, ts=None):
    """The maker-checker gate. Rules:
    - Only the firm may set Reviewed.
    - A client may set Received (by uploading) only.
    - Reviewed requires the item to be Received first.
    Returns (ok, message). Every accepted change is logged;
    rejected attempts are logged too."""
    req = portal_get_request(S, req_id)
    if req is None:
        return False, "Item not found."
    name = portal_client_name(S, req["client_id"])
    if new_status not in STATUSES:
        return False, "Unknown status: %s." % new_status
    if new_status == STATUS_REVIEWED and actor != ACTOR_FIRM:
        portal_log(S, actor, name, "Status change refused",
                   "'%s': only the firm can mark an item "
                   "Reviewed." % req["item"], ts=ts)
        return False, ("Only the firm can mark an item "
                       "Reviewed.")
    if new_status == STATUS_RECEIVED and actor == ACTOR_CLIENT \
            and req["status"] == STATUS_REVIEWED:
        return False, "This item is already Reviewed."
    if new_status == STATUS_REVIEWED \
            and req["status"] != STATUS_RECEIVED:
        return False, ("An item must be Received before it "
                       "can be Reviewed.")
    old = req["status"]
    req["status"] = new_status
    stamp = (ts or _now())[:10]
    if new_status == STATUS_RECEIVED:
        req["received_on"] = stamp
    if new_status == STATUS_REVIEWED:
        req["reviewed_on"] = stamp
    portal_log(S, actor, name,
               "Item reviewed" if new_status == STATUS_REVIEWED
               else "Status changed",
               "'%s': %s -> %s." % (req["item"], old, new_status),
               ts=ts)
    return True, "Status updated."


def portal_record_upload(S, req_id, file_name, file_bytes,
                         actor=ACTOR_CLIENT, ts=None):
    """Record a client upload against a request item and
    move the item to Received. A client upload can never
    move an item to Reviewed (maker-checker)."""
    req = portal_get_request(S, req_id)
    if req is None:
        return False, "Item not found."
    file_id = _next_id(S, "file", "F")
    S["portal_files"][file_id] = {
        "name": file_name, "bytes": file_bytes}
    req["file_name"] = file_name
    req["file_id"] = file_id
    portal_log(S, actor, portal_client_name(S, req["client_id"]),
               "File uploaded",
               "'%s' uploaded for '%s' (%d bytes)." %
               (file_name, req["item"], len(file_bytes)), ts=ts)
    if req["status"] == STATUS_REQUESTED:
        return portal_set_status(S, req_id, STATUS_RECEIVED,
                                  actor, ts=ts)
    return True, "File recorded."


# --- questions (two-way since v88) -------------------------
# A question has a direction: asked_by is the Firm or the
# Client. The OTHER side answers it: the client answers
# firm-asked questions, the firm answers client-asked
# ones. answered_by records who gave the answer, so both
# views can label it honestly ("Your answer" / "Firm's
# answer"). Records restored from a v87 export may lack
# answered_by; the restore fills it in (see
# portal_restore_questions_csv) and the render layer reads
# it with .get() so an old record can never crash the page.

def portal_ask_question(S, client_id, question, actor=ACTOR_FIRM,
                        ts=None):
    q_id = _next_id(S, "q", "Q")
    S["portal_questions"].append({
        "q_id": q_id,
        "client_id": client_id,
        "question": question,
        "asked_by": actor,
        "status": Q_OPEN,
        "answer": "",
        "answered_by": "",
        "asked_on": (ts or _now())[:10],
        "answered_on": "",
    })
    portal_log(S, actor, portal_client_name(S, client_id),
               "Question asked", question, ts=ts)
    return q_id


def portal_answer_question(S, q_id, answer, actor=ACTOR_CLIENT,
                           ts=None):
    for q in S["portal_questions"]:
        if q["q_id"] == q_id:
            q["answer"] = answer
            q["answered_by"] = actor
            q["status"] = Q_ANSWERED
            q["answered_on"] = (ts or _now())[:10]
            portal_log(S, actor,
                       portal_client_name(S, q["client_id"]),
                       "Question answered",
                       "Q: %s | A: %s" % (q["question"], answer),
                       ts=ts)
            return True
    return False


def portal_questions_for(S, client_id, asked_by=None):
    """Questions for one client. asked_by optionally filters
    by direction (ACTOR_FIRM or ACTOR_CLIENT); a record with
    a missing direction counts as Firm-asked, matching the
    restore default."""
    qs = [q for q in S["portal_questions"]
          if q["client_id"] == client_id]
    if asked_by is not None:
        qs = [q for q in qs
              if (q.get("asked_by") or ACTOR_FIRM) == asked_by]
    return qs


# --- ownership and overdue --------------------------------

def portal_next_step_owner(req, today=None):
    """Who owes the next step on a request item."""
    if req["status"] == STATUS_REQUESTED:
        return ACTOR_CLIENT
    if req["status"] == STATUS_RECEIVED:
        return ACTOR_FIRM
    return "-"


def portal_is_overdue(req, today=None):
    if req["status"] == STATUS_REVIEWED:
        return False
    today = today or date.today().isoformat()
    return bool(req["due_date"]) and req["due_date"] < today


def portal_client_summary(S, client_id, today=None):
    """Per-client outstanding summary for the firm view."""
    reqs = portal_requests_for(S, client_id)
    qs = portal_questions_for(S, client_id)
    return {
        "requested": sum(1 for r in reqs
                         if r["status"] == STATUS_REQUESTED),
        "received": sum(1 for r in reqs
                        if r["status"] == STATUS_RECEIVED),
        "reviewed": sum(1 for r in reqs
                        if r["status"] == STATUS_REVIEWED),
        "overdue": sum(1 for r in reqs
                       if portal_is_overdue(r, today)),
        "open_questions": sum(1 for q in qs
                              if q["status"] == Q_OPEN),
        # v88: open questions split by who owes the answer -
        # firm-asked ones wait on the client, client-asked
        # ones wait on the firm (ownership clarity).
        "open_questions_for_client": sum(
            1 for q in qs if q["status"] == Q_OPEN
            and (q.get("asked_by") or ACTOR_FIRM) == ACTOR_FIRM),
        "open_questions_for_firm": sum(
            1 for q in qs if q["status"] == Q_OPEN
            and q.get("asked_by") == ACTOR_CLIENT),
        "with_client": sum(1 for r in reqs
                           if portal_next_step_owner(r) == ACTOR_CLIENT),
        "with_firm": sum(1 for r in reqs
                         if portal_next_step_owner(r) == ACTOR_FIRM),
    }


# --- CSV export / restore (Mira's persistence pattern) ----

_REQ_FIELDS = ["req_id", "client_id", "client_name", "item",
               "due_date", "status", "requested_on",
               "received_on", "reviewed_on", "file_name"]
_Q_FIELDS = ["q_id", "client_id", "client_name", "question",
             "asked_by", "status", "answer", "asked_on",
             "answered_on", "answered_by"]
_AUDIT_FIELDS = ["timestamp", "actor", "client", "action",
                 "detail"]


def _to_csv(rows, fields):
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=fields,
                       extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow(r)
    return buf.getvalue()


def portal_requests_csv(S):
    rows = []
    for r in S["portal_requests"]:
        row = dict(r)
        row["client_name"] = portal_client_name(S, r["client_id"])
        rows.append(row)
    # A client with no request items still gets one blank
    # row, so the restore can rebuild the client record.
    covered = {r["client_id"] for r in S["portal_requests"]}
    for c in S["portal_clients"]:
        if c["client_id"] not in covered:
            rows.append({"client_id": c["client_id"],
                         "client_name": c["name"]})
    return _to_csv(rows, _REQ_FIELDS)


def portal_questions_csv(S):
    rows = []
    for q in S["portal_questions"]:
        row = dict(q)
        row["client_name"] = portal_client_name(S, q["client_id"])
        rows.append(row)
    return _to_csv(rows, _Q_FIELDS)


def portal_restore_questions_csv(S, csv_text, actor=ACTOR_FIRM,
                                 ts=None):
    """Restore questions from an exported questions CSV.
    Backward compatible with the v87 format: a v87 file has
    no answered_by column (the answerer is inferred from
    the direction - the other side answered), and a row
    with a missing or blank asked_by defaults to
    Firm-asked, since in v87 only the firm could ask.
    Replaces the current question list; the restore itself
    is audit-logged, like the requests restore."""
    reader = csv.DictReader(io.StringIO(csv_text))
    questions = []
    for row in reader:
        if not row.get("q_id"):
            continue
        asked_by = (row.get("asked_by") or "").strip() \
            or ACTOR_FIRM
        status = row.get("status", Q_OPEN) or Q_OPEN
        answered_by = (row.get("answered_by") or "").strip()
        if status == Q_ANSWERED and not answered_by:
            answered_by = ACTOR_CLIENT if asked_by == ACTOR_FIRM \
                else ACTOR_FIRM
        questions.append({
            "q_id": row["q_id"],
            "client_id": row.get("client_id", ""),
            "question": row.get("question", ""),
            "asked_by": asked_by,
            "status": status,
            "answer": row.get("answer", ""),
            "answered_by": answered_by,
            "asked_on": row.get("asked_on", ""),
            "answered_on": row.get("answered_on", ""),
        })
    S["portal_questions"] = questions
    for r in questions:
        try:
            n = int(r["q_id"].split("-")[1])
            S["portal_seq"]["q"] = max(S["portal_seq"]["q"], n)
        except Exception:
            pass
    portal_log(S, actor, "(all clients)", "Questions restored",
               "Restored %d questions from CSV."
               % len(questions), ts=ts)
    return len(questions)


def portal_audit_csv(S):
    return _to_csv(S["portal_audit"], _AUDIT_FIELDS)


def portal_csv_text(data):
    """Bytes of a restored CSV as text. Excel saves CSV files with a
    byte-order mark (which would hide the first column's name) or in
    the Windows encoding, so both are accepted."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def portal_restore_requests_csv(S, csv_text, actor=ACTOR_FIRM,
                                ts=None):
    """Restore clients + requests from an exported requests
    CSV (file bytes are not in the CSV - see the header
    notes). Replaces the current client/request lists.
    The audit log is NOT replaced; the restore itself is
    logged, so the record stays continuous."""
    reader = csv.DictReader(io.StringIO(csv_text))
    clients, requests, seen = [], [], set()
    for row in reader:
        cid = row.get("client_id", "")
        if cid and cid not in seen:
            seen.add(cid)
            clients.append({
                "client_id": cid,
                "name": row.get("client_name", "") or cid,
                "contact_name": "", "period_label": "",
                "created_on": "",
            })
        if row.get("req_id"):
            # A blank or unknown status becomes Requested: nothing
            # is ever counted as received or reviewed by accident.
            status = (row.get("status") or "").strip()
            if status not in STATUSES:
                status = STATUS_REQUESTED
            requests.append({
                "req_id": row["req_id"], "client_id": cid,
                "item": row.get("item", ""),
                "due_date": row.get("due_date", ""),
                "status": status,
                "requested_on": row.get("requested_on", ""),
                "received_on": row.get("received_on", ""),
                "reviewed_on": row.get("reviewed_on", ""),
                "file_name": row.get("file_name", ""),
                "file_id": "",
            })
    # Restoring replaces the lists, so a file with nothing in it
    # (the wrong CSV, for example) must not wipe them.
    if not clients:
        raise ValueError("I could not find any clients in that file. "
                         "Please use a Requests CSV exported from this page. "
                         "Nothing was changed.")
    S["portal_clients"] = clients
    S["portal_requests"] = requests
    # keep id counters ahead of anything restored
    for kind, key, rows in (("client", "client_id", clients),
                            ("req", "req_id", requests)):
        for r in rows:
            try:
                n = int(r[key].split("-")[1])
                S["portal_seq"][kind] = max(S["portal_seq"][kind], n)
            except Exception:
                pass
    portal_log(S, actor, "(all clients)", "Portal data restored",
               "Restored %d clients and %d request items from "
               "CSV." % (len(clients), len(requests)), ts=ts)
    return len(clients), len(requests)


# --- v96: Neon snapshot / restore (data layer) ------------
# The snapshot is the JSON-safe part of the portal state:
# clients, requests, questions, audit log and the id
# counters. Uploaded file bytes (portal_files) are NOT in
# the snapshot - same fence as the CSV export. Transient
# per-record keys (anything starting with "_", e.g. the
# upload signature the client view stamps on a request) are
# stripped so they never reach the database.

_PORTAL_SNAPSHOT_KEYS = ("portal_clients", "portal_requests",
                         "portal_questions", "portal_audit",
                         "portal_seq")


def _json_safe(value):
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()
                if not (isinstance(k, str) and k.startswith("_"))}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


def portal_snapshot(S):
    """The portal state as one JSON-serialisable dict."""
    return {key: _json_safe(S.get(key)) for key in
            _PORTAL_SNAPSHOT_KEYS}


def portal_apply_snapshot(S, snap):
    """Replace the portal state with a snapshot loaded from
    the database. File bytes are not restored (they were
    never stored); portal_files starts empty, and restored
    requests keep their file_name so the UI can show the
    'recorded in an earlier session' caption. Malformed
    snapshots are ignored key by key - a bad payload must
    never break the page."""
    if not isinstance(snap, dict):
        return False
    for key in ("portal_clients", "portal_requests",
                "portal_questions", "portal_audit"):
        value = snap.get(key)
        if isinstance(value, list):
            S[key] = value
    seq = snap.get("portal_seq")
    if isinstance(seq, dict):
        merged = {"client": 0, "req": 0, "q": 0, "file": 0}
        for kind in merged:
            try:
                merged[kind] = int(seq.get(kind, 0))
            except Exception:
                pass
        # Never let restored counters fall behind the ids
        # already present, or a new record could reuse one.
        for kind, key, id_field in (
                ("client", "portal_clients", "client_id"),
                ("req", "portal_requests", "req_id"),
                ("q", "portal_questions", "q_id")):
            for row in S.get(key, []):
                try:
                    n = int(str(row.get(id_field, "")).split("-")[1])
                    merged[kind] = max(merged[kind], n)
                except Exception:
                    pass
        S["portal_seq"] = merged
    S["portal_files"] = {}
    return True


# --- demo seed --------------------------------------------

def portal_seed_demo(S, ts=None):
    """One clearly-labelled demo client so the page can be
    clicked through immediately. Synthetic data only."""
    if S["portal_clients"]:
        return None
    cid = portal_add_client(
        S, "Maple Street Retail LLC (demo)",
        contact_name="Demo Owner", period_label="December 2026",
        actor=ACTOR_SYSTEM, ts=ts)
    reqs = portal_requests_for(S, cid)
    if len(reqs) >= 2:
        portal_record_upload(S, reqs[0]["req_id"],
                             "bank-statement-dec-2026.pdf",
                             b"%PDF-1.4 demo file - not a real "
                             b"statement", actor=ACTOR_CLIENT,
                             ts=ts)
        portal_record_upload(S, reqs[1]["req_id"],
                             "card-statement-dec-2026.pdf",
                             b"%PDF-1.4 demo file - not a real "
                             b"statement", actor=ACTOR_CLIENT,
                             ts=ts)
        portal_set_status(S, reqs[0]["req_id"], STATUS_REVIEWED,
                          ACTOR_FIRM, ts=ts)
    portal_ask_question(
        S, cid,
        "Were there any cash sales in December that were not "
        "run through the POS?", actor=ACTOR_FIRM, ts=ts)
    q2 = portal_ask_question(
        S, cid,
        "Who is the contact for payroll changes this month?",
        actor=ACTOR_FIRM, ts=ts)
    portal_answer_question(S, q2, "The owner - same as last "
                           "month.", actor=ACTOR_CLIENT, ts=ts)
    # v88: one question the client asked the firm, left open
    # so the firm view's "Questions from this client"
    # section (and its answer box) shows on first open.
    portal_ask_question(
        S, cid,
        "Can I drop off paper receipts at your office "
        "instead of uploading them?", actor=ACTOR_CLIENT,
        ts=ts)
    portal_log(S, ACTOR_SYSTEM, "Maple Street Retail LLC (demo)",
               "Demo data loaded",
               "Synthetic demo client created for review "
               "purposes.", ts=ts)
    return cid


# ==========================================================
# Render layer. Called from app.py's page routing; st and pd
# are the app's own imports, matching the v81-v86 pattern of
# page blocks living inside app.py.
# ==========================================================

# --- v96: Neon sync (render layer) -------------------------
# Load once per signed-in user per session, then save
# whenever the state has moved since the last load/save.
# Every portal mutation is followed by st.rerun(), so the
# save check at the top of the NEXT render always sees the
# change - no mutation site needs to know the DB exists.
# All of it fails soft: no sign-in, no database, or Neon
# unreachable leaves the session-only behaviour untouched.

_PORTAL_DB_STORE_KEY = "client_portal"


def _signed_in_email(st):
    """The signed-in user's email, read the same way
    src/auth_gate.py reads st.user - or None when nobody is
    signed in (including the demo-entry path). Never raises."""
    try:
        if not bool(st.user.is_logged_in):
            return None
        return getattr(st.user, "email", None) or None
    except Exception:
        return None


def _db_store():
    try:
        from src import db_store
        return db_store
    except Exception:
        try:
            import db_store
            return db_store
        except Exception:
            return None


def _portal_db_load(st, S):
    """First portal render for a signed-in user: pull the
    saved portal state from Neon (if any) into the session.
    Runs once per user per session (flag in session state)."""
    email = _signed_in_email(st)
    if not email:
        return
    if st.session_state.get("portal_db_user") == email:
        return
    store = _db_store()
    if store is None or not store.available():
        return
    snap = store.load_json(email, _PORTAL_DB_STORE_KEY)
    if snap:
        portal_apply_snapshot(S, snap)
    st.session_state["portal_db_user"] = email


def _portal_db_save_if_changed(st, S):
    """Persist the portal state when it differs from the
    last loaded/saved snapshot. The first call after a load
    only sets the baseline (so the demo seed or a fresh
    empty state is not written back unprompted); a failed
    save leaves the baseline untouched so the next render
    retries."""
    email = st.session_state.get("portal_db_user")
    if not email or _signed_in_email(st) != email:
        return
    store = _db_store()
    if store is None or not store.available():
        return
    current = portal_snapshot(S)
    if "portal_db_last" not in st.session_state:
        st.session_state["portal_db_last"] = current
        return
    if current != st.session_state["portal_db_last"]:
        if store.save_json(email, _PORTAL_DB_STORE_KEY, current):
            st.session_state["portal_db_last"] = current


def render_client_portal(st, pd):
    S = portal_init(st.session_state)
    _portal_db_load(st, S)
    if not S["portal_clients"]:
        portal_seed_demo(S)
    _portal_db_save_if_changed(st, S)

    st.subheader("Client Portal")
    st.caption("Clients submit; the firm reviews. Nothing "
               "is final until the firm has marked it "
               "Reviewed - AI drafts, the accountant decides.")
    st.info(PORTAL_SECURITY_BANNER)
    with st.expander("Full confidentiality and security "
                     "note"):
        st.write(PORTAL_SECURITY_NOTE)

    view = st.radio(
        "View", ["Firm view", "Client view"], horizontal=True,
        key="portal_view",
        help="Demo toggle. A production build would give the "
             "firm and each client separate logins; this "
             "staging build has no authentication.")
    clients = S["portal_clients"]
    names = {c["client_id"]: c["name"] for c in clients}

    if view == "Firm view":
        _render_firm_view(st, pd, S, names)
    else:
        _render_client_view(st, pd, S, names)


def _status_display(req, today=None):
    label = STATUS_LABELS[req["status"]]
    if portal_is_overdue(req, today):
        label += " - OVERDUE"
    return label


def _requests_frame(pd, S, client_id):
    rows = []
    for r in portal_requests_for(S, client_id):
        rows.append({
            "Item": r["item"],
            "Due": r["due_date"],
            "Status": _status_display(r),
            "Next step": portal_next_step_owner(r),
            "File received": r["file_name"] or "-",
        })
    return pd.DataFrame(rows)


def _render_firm_view(st, pd, S, names):
    st.markdown("#### Firm view")
    if not names:
        st.write("No clients yet. Add the first client below.")
    else:
        # --- outstanding summary across clients ----------
        st.markdown("**Outstanding items by client**")
        summary_rows = []
        for cid, cname in names.items():
            s = portal_client_summary(S, cid)
            summary_rows.append({
                "Client": cname,
                "Awaiting client": s["requested"],
                "Awaiting firm review": s["received"],
                "Reviewed": s["reviewed"],
                "Overdue": s["overdue"],
                "Questions awaiting client":
                    s["open_questions_for_client"],
                "Questions awaiting firm":
                    s["open_questions_for_firm"],
            })
        st.dataframe(pd.DataFrame(summary_rows),
                     width="stretch", hide_index=True)

        client_id = st.selectbox(
            "Client", list(names.keys()),
            format_func=lambda cid: names[cid],
            key="portal_firm_client")
        client = next(c for c in S["portal_clients"]
                      if c["client_id"] == client_id)
        cs = portal_client_summary(S, client_id)
        st.markdown("#### %s" % client["name"])
        _period = ("Period: %s · " % client["period_label"]
                   ) if client["period_label"] else ""
        st.caption(
            "%s%d awaiting the client, %d awaiting review, "
            "%d reviewed, %d overdue." % (
                _period, cs["requested"], cs["received"],
                cs["reviewed"], cs["overdue"]))

        # --- request checklist ---------------------------
        st.markdown("**Document requests**")
        reqs = portal_requests_for(S, client_id)
        if reqs:
            st.dataframe(_requests_frame(pd, S, client_id),
                         width="stretch",
                         hide_index=True)
        else:
            st.write("No request items for this client yet. "
                     "Add the first item below.")

        for r in reqs:
            cols = st.columns([5, 2, 2, 1])
            cols[0].write("**%s** · due %s · %s" %
                          (r["item"], r["due_date"],
                           _status_display(r)))
            if r["file_id"] and r["file_id"] in S["portal_files"]:
                f = S["portal_files"][r["file_id"]]
                cols[1].download_button(
                    "Download file", data=f["bytes"],
                    file_name=f["name"],
                    key="portal_dl_%s" % r["req_id"])
            elif r["file_name"]:
                cols[1].caption("File recorded in an earlier "
                                "session (not stored).")
            if r["status"] == STATUS_RECEIVED:
                if cols[2].button("Mark Reviewed",
                                  key="portal_review_%s"
                                      % r["req_id"]):
                    ok, msg = portal_set_status(
                        S, r["req_id"], STATUS_REVIEWED,
                        ACTOR_FIRM)
                    (st.success if ok else st.error)(msg)
                    st.rerun()
            if r["status"] == STATUS_RECEIVED:
                if cols[2].button("Return to Requested",
                                  key="portal_return_%s"
                                      % r["req_id"]):
                    ok, msg = portal_set_status(
                        S, r["req_id"], STATUS_REQUESTED,
                        ACTOR_FIRM)
                    (st.success if ok else st.error)(msg)
                    st.rerun()
            if cols[3].button("Remove",
                              key="portal_rm_%s" % r["req_id"]):
                portal_remove_request(S, r["req_id"], ACTOR_FIRM)
                st.rerun()

        with st.expander("Add a request item for this client"):
            new_item = st.text_input(
                "Item", key="portal_new_item")
            new_due = st.date_input(
                "Due date", value=date.today(),
                key="portal_new_due")
            if st.button("Add request", key="portal_add_req"):
                if new_item.strip():
                    portal_add_request(
                        S, client_id, new_item.strip(),
                        new_due.isoformat(), actor=ACTOR_FIRM)
                    st.rerun()
                else:
                    st.error("Enter the item to request.")

        # --- questions the firm asked this client --------
        st.markdown("**Questions for this client**")
        qs = portal_questions_for(S, client_id,
                                  asked_by=ACTOR_FIRM)
        if not qs:
            st.write("No questions for this client yet.")
        for q in qs:
            st.write("**%s** - %s (asked by %s, %s)" %
                     (q["question"], q["status"], q["asked_by"],
                      q["asked_on"]))
            if q["answer"]:
                st.write("Answer (%s): %s" %
                         (q["answered_on"], q["answer"]))
        with st.expander("Ask this client a question"):
            new_q = st.text_area("Question",
                                 key="portal_new_q")
            if st.button("Add question", key="portal_ask"):
                if new_q.strip():
                    portal_ask_question(S, client_id,
                                        new_q.strip(),
                                        actor=ACTOR_FIRM)
                    st.rerun()
                else:
                    st.error("Enter a question.")

        # --- questions this client asked the firm (v88) --
        st.markdown("**Questions from this client**")
        cqs = portal_questions_for(S, client_id,
                                   asked_by=ACTOR_CLIENT)
        if not cqs:
            st.write("This client has not asked any "
                     "questions yet.")
        for q in cqs:
            if q["status"] == Q_ANSWERED:
                st.write("**%s** - Answered" % q["question"])
                st.write("Firm's answer (%s): %s" %
                         (q["answered_on"], q["answer"]))
            else:
                st.write("**%s** - awaiting the firm's reply "
                         "(asked %s)"
                         % (q["question"], q["asked_on"]))
                ans = st.text_area(
                    "Your answer",
                    key="portal_firm_ans_%s" % q["q_id"])
                if st.button("Submit answer",
                             key="portal_firm_ans_btn_%s"
                                 % q["q_id"]):
                    if ans.strip():
                        portal_answer_question(
                            S, q["q_id"], ans.strip(),
                            actor=ACTOR_FIRM)
                        st.rerun()
                    else:
                        st.error("Enter an answer first.")

    # --- add a client -------------------------------------
    with st.expander("Add a client"):
        c_name = st.text_input("Client name",
                               key="portal_c_name")
        c_contact = st.text_input("Contact name",
                                  key="portal_c_contact")
        c_period = st.text_input("Period label (e.g. "
                                 "December 2026)",
                                 key="portal_c_period")
        c_template = st.checkbox(
            "Start with the standard request checklist",
            value=True, key="portal_c_template")
        if st.button("Add client", key="portal_add_client"):
            if c_name.strip():
                portal_add_client(
                    S, c_name.strip(),
                    contact_name=c_contact.strip(),
                    period_label=c_period.strip(),
                    with_template=c_template,
                    actor=ACTOR_FIRM)
                st.rerun()
            else:
                st.error("Enter the client name.")

    if names:
        # --- records: audit log + CSV (collapsed) ----
        with st.expander("Records - audit log and CSV "
                         "export / restore"):
            _render_records(st, pd, S)


def _render_records(st, pd, S):
    # --- audit log (read-only) ------------------------
    st.markdown("**Audit log**")
    st.caption(
        "Every action in this portal is recorded with "
        "its time and who did it. Entries are append-only: "
        "they cannot be edited or deleted here.")
    audit = portal_audit_for(S)
    if audit:
        st.dataframe(pd.DataFrame(audit),
                     width="stretch",
                     hide_index=True)
    else:
        st.write("No audit entries yet.")

    # --- export / restore ----------------------------
    st.markdown("**Portal records (CSV)**")
    st.caption(
        "Mira's records pattern: the downloaded CSV is "
        "the permanent record. File bytes are not in the "
        "CSV - download individual files above while "
        "this session is open.")
    c1, c2, c3 = st.columns(3)
    c1.download_button(
        "Requests CSV", data=portal_requests_csv(S),
        file_name="portal_requests.csv", mime="text/csv",
        key="portal_csv_req")
    c2.download_button(
        "Questions CSV", data=portal_questions_csv(S),
        file_name="portal_questions.csv", mime="text/csv",
        key="portal_csv_q")
    c3.download_button(
        "Audit log CSV", data=portal_audit_csv(S),
        file_name="portal_audit_log.csv", mime="text/csv",
        key="portal_csv_audit")
    up = st.file_uploader(
        "Restore requests from a previously exported "
        "Requests CSV", type=["csv"],
        key="portal_restore")
    if up is not None and st.button(
            "Restore", key="portal_restore_btn"):
        try:
            n_c, n_r = portal_restore_requests_csv(
                S, portal_csv_text(up.getvalue()),
                actor=ACTOR_FIRM)
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.success("Restored %d clients and %d request "
                       "items." % (n_c, n_r))
            st.rerun()


def _render_client_view(st, pd, S, names):
    st.markdown("#### Client view")
    st.caption(
        "Demo only: in this staging build you pick which "
        "client you are viewing as. A production build "
        "would use a secure client login, and a client "
        "would only ever see their own list.")
    if not names:
        st.write("No clients have been set up yet.")
        return
    client_id = st.selectbox(
        "Viewing as", list(names.keys()),
        format_func=lambda cid: names[cid],
        key="portal_client_self")
    reqs = portal_requests_for(S, client_id)
    outstanding = [r for r in reqs
                   if r["status"] == STATUS_REQUESTED]
    received = [r for r in reqs
                if r["status"] == STATUS_RECEIVED]
    reviewed = [r for r in reqs
                if r["status"] == STATUS_REVIEWED]

    st.markdown("**Still outstanding: %d item(s)**"
                % len(outstanding))
    if not outstanding:
        st.write("Nothing is outstanding. Everything "
                 "requested has been provided.")
    for r in outstanding:
        st.write("**%s** - due %s%s" %
                 (r["item"], r["due_date"],
                  " - OVERDUE" if portal_is_overdue(r) else ""))
        up = st.file_uploader(
            "Upload for: %s" % r["item"],
            key="portal_up_%s" % r["req_id"])
        if up is not None:
            sig = "%s:%d" % (up.name, up.size)
            if r.get("_upload_sig") != sig:
                ok, msg = portal_record_upload(
                    S, r["req_id"], up.name, up.getvalue(),
                    actor=ACTOR_CLIENT)
                r["_upload_sig"] = sig
                (st.success if ok else st.error)(
                    "Received: %s. The firm will review it."
                    % up.name if ok else msg)
                st.rerun()

    if received or reviewed:
        st.markdown("**With the firm**")
        rows = []
        for r in received:
            rows.append({
                "Item": r["item"],
                "Status": STATUS_LABELS[STATUS_RECEIVED],
                "Date": r["received_on"] or "-",
            })
        for r in reviewed:
            rows.append({
                "Item": r["item"],
                "Status": STATUS_LABELS[STATUS_REVIEWED],
                "Date": r["reviewed_on"] or "-",
            })
        st.dataframe(pd.DataFrame(rows),
                     width="stretch", hide_index=True)

    st.markdown("**Questions from your firm**")
    qs = portal_questions_for(S, client_id, asked_by=ACTOR_FIRM)
    open_qs = [q for q in qs if q["status"] == Q_OPEN]
    if not qs:
        st.write("No questions at the moment.")
    for q in open_qs:
        st.write("**%s**" % q["question"])
        ans = st.text_area("Your answer",
                           key="portal_ans_%s" % q["q_id"])
        if st.button("Submit answer",
                     key="portal_ans_btn_%s" % q["q_id"]):
            if ans.strip():
                portal_answer_question(S, q["q_id"],
                                       ans.strip(),
                                       actor=ACTOR_CLIENT)
                st.rerun()
            else:
                st.error("Enter an answer first.")
    for q in qs:
        if q["status"] == Q_ANSWERED:
            st.write("%s\n\nYour answer (%s): %s" %
                     (q["question"], q["answered_on"],
                      q["answer"]))

    # --- the client asks the firm (v88) -------------------
    st.markdown("**Ask your firm a question**")
    own_q = st.text_area(
        "Your question",
        key="portal_client_new_q",
        help="Anything you need to ask your accounting "
             "firm. They will see it in the portal and "
             "answer it here.")
    if st.button("Submit question", key="portal_client_ask"):
        if own_q.strip():
            portal_ask_question(S, client_id, own_q.strip(),
                                actor=ACTOR_CLIENT)
            st.rerun()
        else:
            st.error("Enter a question first.")

    st.markdown("**Your questions**")
    own = portal_questions_for(S, client_id,
                               asked_by=ACTOR_CLIENT)
    if not own:
        st.write("You have not asked your firm any "
                 "questions yet.")
    for q in own:
        if q["status"] == Q_ANSWERED:
            st.write("**%s**" % q["question"])
            st.write("Firm's answer (%s): %s" %
                     (q["answered_on"], q["answer"]))
        else:
            st.write("**%s**\n\nAwaiting the firm's reply."
                     % q["question"])

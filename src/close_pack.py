"""v79 flagship close: owners, due dates, log,
and the one-click Close Evidence Pack PDF.

"'Review with the team' is not a task." Every
checklist step gets a named owner and a due date;
Mira flags steps that are overdue or unassigned.
Every checklist action is written to a log
(who / what / when) automatically.

The Evidence Pack is the firm-grade artifact:
checklist with owners/dates/status, bank rec
summary with the tie-out proof, Reviewer flags,
anomaly flags and their reviewed reasons (the
logged overrides), manual confirms, the action
log, and preparer/reviewer sign-off lines. It
only ever contains real session/workspace data -
demo data is labelled PRACTICE DATA on its face -
and an incomplete close or open flags are stated
honestly as NOT FINAL. No fake complete stamp.

The PDF is written by a small pure-Python writer
(no new dependency on Streamlit Cloud) and is
lazy-imported by the app, so pages stay fast.
"""
import textwrap
from datetime import date, datetime

LOG_KEY = "close_log"
ASSIGN_KEY = "close_assignments"
MAX_LOG = 500


def log_action(session, who, what):
    """Append one checklist action. Never raises:
    logging must not break the close."""
    try:
        log = session.get(LOG_KEY)
        if log is None:
            log = []
            session[LOG_KEY] = log
        log.append({
            "when": datetime.now().strftime(
                "%Y-%m-%d %H:%M"),
            "who": str(who or "You"),
            "what": str(what),
        })
        del log[:-MAX_LOG]
    except Exception:
        pass


def assignment(session, step_name):
    """(owner, due_date_or_None) for a step."""
    raw = ((session or {}).get(ASSIGN_KEY)
           or {}).get(step_name) or {}
    owner = str(raw.get("owner") or "")
    due = None
    if raw.get("due"):
        try:
            due = date.fromisoformat(str(raw["due"]))
        except Exception:
            due = None
    return owner, due


def set_assignment(session, step_name, owner, due):
    """Store owner/due; log only real changes.
    Returns True if anything changed."""
    book = dict((session or {}).get(ASSIGN_KEY)
                or {})
    old_owner, old_due = assignment(session,
                                    step_name)
    owner = str(owner or "").strip()
    if owner == old_owner and due == old_due:
        return False
    book[step_name] = {
        "owner": owner,
        "due": due.isoformat() if due else None,
    }
    session[ASSIGN_KEY] = book
    log_action(
        session, owner or "You",
        "Assigned '" + step_name + "' to "
        + (owner or "(no owner)")
        + (", due " + due.isoformat()
           if due else ", no due date"))
    return True


def step_flags(steps, session, today=None):
    """Overdue / unassigned flags for checklist
    steps [(name, state, evidence), ...].
    Returns (overdue_names, unassigned_names)."""
    today = today or date.today()
    overdue, unassigned = [], []
    for step in steps:
        name, state = step[0], step[1]
        owner, due = assignment(session, name)
        if state != "done" and not owner:
            unassigned.append(name)
        if (state != "done" and due is not None
                and due < today):
            overdue.append(name)
    return overdue, unassigned


def close_verdict(steps, reviewer_problems,
                  radar_open):
    """Honest close status. Firm standard: open
    Reviewer/anomaly problem flags mean NOT
    FINAL, whatever the checklist says."""
    done = len([s for s in steps
                if s[1] == "done"])
    total = len(steps)
    if reviewer_problems or radar_open:
        return ("NOT FINAL - open review flags",
                done, total)
    if total and done == total:
        return ("COMPLETE - ready for sign-off",
                done, total)
    return ("IN PROGRESS - not complete",
            done, total)


# --- minimal pure-Python PDF writer -------------

def _esc(text):
    return (str(text)
            .replace("\\", "\\\\")
            .replace("(", "\\(")
            .replace(")", "\\)")
            .encode("latin-1", "replace")
            .decode("latin-1"))


def _pdf_bytes(pages):
    """pages: list of pages, each a list of
    (font_size, bold, text) lines."""
    objects = []

    def add(body):
        objects.append(body)
        return len(objects)

    font = add("<< /Type /Font /Subtype /Type1 "
               "/BaseFont /Helvetica >>")
    font_b = add("<< /Type /Font /Subtype /Type1 "
                 "/BaseFont /Helvetica-Bold >>")
    page_ids = []
    content_ids = []
    for lines in pages:
        stream = ["BT"]
        y = 770
        for size, bold, text in lines:
            stream.append(
                "/F%d %d Tf 48 %d Td (%s) Tj"
                % (2 if bold else 1, size, y,
                   _esc(text)))
            # Td is relative; reset via Tm instead.
            stream[-1] = (
                "/F%d %d Tf 1 0 0 1 48 %d Tm "
                "(%s) Tj"
                % (2 if bold else 1, size, y,
                   _esc(text)))
            y -= int(size * 1.55)
        stream.append("ET")
        data = "\n".join(stream).encode("latin-1")
        cid = add("<< /Length %d >>\nstream\n"
                  % len(data)
                  + data.decode("latin-1")
                  + "\nendstream")
        content_ids.append(cid)
    pages_id_placeholder = None
    for cid in content_ids:
        pid = add(
            "<< /Type /Page /Parent %d 0 R "
            "/MediaBox [0 0 612 792] "
            "/Contents %d 0 R /Resources "
            "<< /Font << /F1 %d 0 R /F2 %d 0 R >> >>"
            " >>" % (0, cid, font, font_b))
        page_ids.append(pid)
    pages_id = add(
        "<< /Type /Pages /Kids [%s] /Count %d >>"
        % (" ".join("%d 0 R" % p for p in page_ids),
           len(page_ids)))
    # Patch the parent reference now it is known.
    for pid in page_ids:
        objects[pid - 1] = objects[pid - 1].replace(
            "/Parent 0 0 R",
            "/Parent %d 0 R" % pages_id)
    catalog = add("<< /Type /Catalog /Pages %d 0 R >>"
                  % pages_id)

    out = [b"%PDF-1.4\n"]
    offsets = []
    pos = len(out[0])
    for i, body in enumerate(objects, start=1):
        offsets.append(pos)
        chunk = ("%d 0 obj\n%s\nendobj\n"
                 % (i, body)).encode("latin-1")
        out.append(chunk)
        pos += len(chunk)
    xref = pos
    lines = ["xref", "0 %d" % (len(objects) + 1),
             "0000000000 65535 f "]
    for off in offsets:
        lines.append("%010d 00000 n " % off)
    lines += ["trailer",
              "<< /Size %d /Root %d 0 R >>"
              % (len(objects) + 1, catalog),
              "startxref", str(xref), "%%EOF"]
    out.append(("\n".join(lines) + "\n").encode(
        "latin-1"))
    return b"".join(out)


class _Doc:
    """Line-flow helper with pagination."""

    def __init__(self):
        self.pages = [[]]
        self.y = 770

    def line(self, text, size=10, bold=False,
             gap=0):
        self.y -= gap
        need = int(size * 1.55)
        if self.y - need < 48:
            self.pages.append([])
            self.y = 770
        self.pages[-1].append((size, bold, text))
        self.y -= need

    def wrap(self, text, size=10, bold=False,
             indent=""):
        width = 92 if size <= 10 else 70
        for part in textwrap.wrap(
                str(text), width=width) or [""]:
            self.line(indent + part, size, bold)

    def rule(self):
        self.line("-" * 88, 9)


def _money(v):
    try:
        if v is None or float(v) != float(v):
            return "not verified"
        return "$" + format(float(v), ",.2f")
    except Exception:
        return str(v)


def build_evidence_pack(session, steps,
                        reviewer_findings,
                        radar_findings,
                        radar_reviewed,
                        radar_open,
                        preparer="", reviewer="",
                        today=None):
    """Build the Close Evidence Pack PDF bytes
    from real session data only.

    steps: [(name, state, evidence), ...] from
    the live checklist. Rec data comes from
    session["result"], or session["demo_result"]
    (labelled PRACTICE DATA) when no real close
    has run.
    """
    today = today or date.today()
    get = (session or {}).get
    result = get("result") or {}
    demo = get("demo_result") or {}
    is_demo = not result and bool(demo)
    rec = result if result else demo

    problems = [f for f in (reviewer_findings or [])
                if f.get("level") == "problem"]
    notes = [f for f in (reviewer_findings or [])
             if f.get("level") != "problem"]
    verdict, done, total = close_verdict(
        steps, len(problems), radar_open)
    overdue, unassigned = step_flags(
        steps, session, today)

    doc = _Doc()
    doc.line("Mira - Close Evidence Pack", 18, True)
    doc.line("AI drafts, the accountant decides.", 11)
    if is_demo:
        doc.line("PRACTICE DATA - built from the "
                 "60-second demo rec, not a real "
                 "company close.", 11, True)
    doc.line("Generated " + today.isoformat()
             + " from this session's real work.",
             10)
    doc.rule()
    doc.line("Close status: " + verdict, 13, True)
    doc.line("%d of %d checklist steps complete."
             % (done, total), 10)
    if problems:
        doc.wrap("NOT FINAL: %d open Reviewer "
                 "problem flag(s). Firm standard: "
                 "a close is not final while "
                 "Reviewer flags are open."
                 % len(problems), 10, True)
    if radar_open:
        doc.wrap("NOT FINAL: %d unreviewed anomaly "
                 "problem flag(s)." % radar_open,
                 10, True)
    if overdue:
        doc.wrap("Overdue steps: "
                 + "; ".join(overdue), 10, True)
    if unassigned:
        doc.wrap("Steps with no named owner: "
                 + "; ".join(unassigned), 10)

    doc.line("1. Close checklist - owners, due "
             "dates, status", 13, True, gap=10)
    for name, state, evidence in steps:
        owner, due = assignment(session, name)
        mark = {"done": "[x]", "blocked": "[!]",
                "open": "[ ]"}.get(state, "[ ]")
        doc.wrap("%s %s - %s" % (mark, name, state),
                 10, True)
        doc.wrap("Owner: %s | Due: %s%s"
                 % (owner or "(no owner named)",
                    due.isoformat() if due
                    else "(no due date)",
                    " | OVERDUE" if name in overdue
                    else ""), 10, indent="    ")
        doc.wrap("Evidence: " + str(evidence), 10,
                 indent="    ")

    doc.line("2. Bank reconciliation and tie-out",
             13, True, gap=10)
    proof = rec.get("proof")
    if proof is None:
        doc.wrap("No bank reconciliation has run "
                 "in this session yet - nothing "
                 "to evidence here.")
    else:
        smart = rec.get("smart")
        matched = rec.get("matched")
        n_matched = (len(smart) if smart is not None
                     else len(matched)
                     if matched is not None else 0)
        doc.line("Matched lines: %d" % n_matched, 10)
        from src.bank_rec import saved_status
        rec_state, rec_why = saved_status(rec)
        doc.line("Result: " + rec_state, 11, True)
        doc.wrap(rec_why, 10, indent="    ")
        try:
            for row in proof.to_dict("records"):
                doc.wrap("%s: %s" % (
                    row.get("item", ""),
                    _money(row.get("amount"))),
                    10, indent="    ")
            unexpl = float(proof["amount"].iloc[-1])
            doc.line("Unexplained difference: "
                     + _money(unexpl)
                     + " (must be $0.00)", 11, True)
        except Exception:
            doc.wrap("Tie-out proof could not be "
                     "read - run the reconciliation "
                     "again.")
        journals = rec.get("journals")
        if journals is not None:
            doc.line("Draft journals in pack: %d "
                     "(drafts only - nothing "
                     "posted automatically)"
                     % len(journals), 10)

    doc.line("3. Reviewer flags", 13, True, gap=10)
    if reviewer_findings is None:
        doc.wrap("The Reviewer has not run on "
                 "this close yet.")
    elif not reviewer_findings:
        doc.wrap("Reviewer ran - no flags.")
    else:
        for f in problems:
            doc.wrap("[PROBLEM - OPEN] "
                     + str(f.get("message", "")), 10)
        for f in notes:
            doc.wrap("[note] "
                     + str(f.get("message", "")), 10)

    doc.line("4. Anomaly flags and logged "
             "overrides", 13, True, gap=10)
    if not radar_findings:
        doc.wrap("Anomaly Radar has not run, or "
                 "found nothing, in this session.")
    else:
        reviewed = radar_reviewed or {}
        try:
            from src.anomalies import finding_key
        except Exception:
            finding_key = lambda f: str(f.get(
                "message", ""))[:80]
        for f in radar_findings:
            key = finding_key(f)
            state = ("reviewed" if key in reviewed
                     else "OPEN")
            doc.wrap("[%s - %s] %s" % (
                str(f.get("level", "")).upper(),
                state, f.get("message", "")), 10)
            if key in reviewed:
                reason = (reviewed[key] or {}).get(
                    "reason", "")
                doc.wrap("Override reason logged: "
                         + (reason or "(none given)"),
                         10, indent="    ")

    doc.line("5. Manual confirms", 13, True, gap=10)
    na = get("close_na") or {}
    confirmed = [k for k, v in na.items() if v]
    if confirmed:
        for k in sorted(confirmed):
            doc.wrap("- Confirmed by hand: " + str(k)
                     + " (manual confirm, not an "
                     "app check)", 10)
    else:
        doc.wrap("None - every completed step was "
                 "evidenced by work in the app.")

    doc.line("6. Checklist action log", 13, True,
             gap=10)
    log = get(LOG_KEY) or []
    if log:
        for entry in log[-100:]:
            doc.wrap("%s | %s | %s" % (
                entry.get("when", ""),
                entry.get("who", ""),
                entry.get("what", "")), 9)
    else:
        doc.wrap("No checklist actions logged yet.")

    doc.line("7. Sign-off", 13, True, gap=10)
    doc.line("Prepared by: "
             + (preparer or "____________________")
             + "    Date: ____________", 11)
    doc.line("Reviewed and approved by: "
             + (reviewer or "____________________")
             + "    Date: ____________", 11)
    doc.wrap("Sign-off confirms a human reviewed "
             "this pack. Mira drafted; the "
             "accountant decides. Nothing in "
             "this pack was posted automatically.",
             9)
    doc.rule()
    doc.line("Mira is AI and can make mistakes. "
             "Verify before posting.", 9)
    return _pdf_bytes(doc.pages)

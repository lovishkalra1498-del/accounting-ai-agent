"""v72: Mira's tool layer - MCP Stage 1 (typed tool-calling).

This module is the "plug" from the MCP spec
(~/workspace/proactivity/mcp-spec/mcp-spec.md): it wraps
the agent's EXISTING engines as tools Mira can call from
her panel chat, inside permission fences, with every call
written to an audit log. Stage 1 is internal tool-calling
in typed chat only - it is NOT the external MCP protocol
(that is Stage 2) and it does not drive her voice (Stage 3).

The tools (all engines that already existed - nothing here
re-implements any engine's math):

  run_bank_reconciliation - src.smart_match.smart_match +
      src.reconcile.tie_out over the session's bank
      statement and GL lines.
  run_card_reconciliation - src.card_rec.match_card_records
      + check_tie_out over the session's card uploads.
  read_this_invoice / read_this_receipt - the v50 readers
      (src.invoice_import.extract_invoice /
      src.receipt_import.extract_receipt) over the file
      attached in Mira's panel.
  check_for_duplicates - src.duplicates.
      find_duplicate_warnings (v42) + src.anomalies.
      scan_transactions (v56 radar) over the session's
      AP/AR data.
  review_this - the Reviewer (src.reviewer) over a result
      produced earlier in the same conversation, or over
      a page run already in the session.
  cash_flow_lookahead - src.cashflow.project (v60) over
      the session's stored lookahead inputs, or built
      from AP/AR open items + manual entries.
  get_chart_of_accounts - the QuickBooks SANDBOX
      chart of accounts, read through a true MCP
      round-trip (src.mcp_client ->
      src.qb_mcp_server) - Stage 2 (v73). The
      server is read-only by construction.
  get_trial_balance, get_customer_balances,
  get_vendor_balances, get_open_invoices,
  get_open_bills, get_profit_and_loss,
  get_balance_sheet, get_cash_flow, get_ar_aging,
  get_ap_aging, get_recent_transactions,
  get_account_activity - v77 ("Mira reads
      everything from QuickBooks"): the rest of
      the sandbox company's books - its reports
      and open items - read through the SAME MCP
      round-trip, the SAME dispatch below and the
      SAME fences. The twelve only widen what
      Mira can READ; the server still offers no
      write tool at all.

STAGE 2 (v73) - THE REAL MCP PLUG: one tool,
get_chart_of_accounts, does not call an in-app
engine. It goes over the Model Context Protocol
to a separate server process (src.qb_mcp_server)
that reads the QuickBooks SANDBOX company. The
fences below bind it like every other tool, plus
two of its own: the server offers no write tool
at all, and its data calls are pinned to the
sandbox host. Credentials reach the server only
through the subprocess environment; tokens live
in the session, are never written to disk, and
never enter the audit log (the log records the
call and its result summary, with the server
named). The one extra session write this layer
may perform is refreshing
session["qb_connection"] when Intuit rotates
the tokens mid-read - connection state, never
page or book state.

THE FENCES (enforced here, in code - the spec's law):
  - Tools read ONLY data already in the app session:
    page uploads, page runs, the panel attachment. The
    one exception is read-only: when a Month-End Close
    run happened in this session, the bank tool may read
    the app's own working files (data/bank.csv,
    data/gl_cash.csv) through the app's own loaders -
    exactly the files that Close run wrote from the
    user's uploads. Nothing else on disk is ever read.
  - No tool posts, pays, sends, files, deletes, or
    closes anything. There is no code path from any
    tool to a book-changing action: every tool only
    computes and reports. Tools never write into the
    session's page/book state - the single session key
    this layer writes is the audit log itself.
  - No tool reaches the network beyond the app's
    existing Anthropic calls (the two readers call the
    same API the reader pages already call).
  - A tool asked to act outside its fence - unknown
    tool name, a target that does not exist, data that
    is not in the session - refuses, says so plainly,
    and the refusal is written to the audit log like
    every other call.

THE AUDIT LOG: every dispatch appends one entry to
session["mira_tool_log"]: when it happened, what the
user asked, the tool, WHY Mira called it (each tool's
input schema requires her to state a reason), a summary
of what went in, the outcome (ok / refused / error),
and a summary of what came back. audit_log_csv()
renders the log as a CSV a non-technical reviewer can
read - the downloaded CSV is the permanent record, the
same pattern as the payroll ledger and the pairing
CSVs elsewhere in the app.

EVIDENCE STANDARD (the firm-grade bar): every tool
result is a small workpaper - findings first, then the
evidence behind them (the actual lines, amounts and
dates from the engine), a confidence indicator wherever
the engine provides one (match scores, Exact/Likely,
the readers' sure/unsure flags, the radar's attention
levels), and a plain-English statement of what the
result does NOT do (nothing was posted or changed).
"""

import base64
import csv
import io
from datetime import date, datetime

from src.anomalies import scan_transactions
from src.anomalies import summarize as _radar_summarize
from src.card_rec import check_tie_out as _card_tie_out
from src.card_rec import match_card_records as _card_match
from src.cashflow import events_from_manual as _cf_events_manual
from src.cashflow import events_from_open_items as _cf_events_open
from src.cashflow import fmt_money as _cf_money
from src.cashflow import parse_amount_cents as _cf_parse_cents
from src.cashflow import project as _cf_project
from src.cashflow import review_projection as _cf_review
from src.clean import load_bank as _load_bank
from src.clean import load_gl as _load_gl
from src.duplicates import find_duplicate_warnings as _dup_find
from src.invoice_import import extract_invoice as _extract_invoice
from src.receipt_import import extract_receipt as _extract_receipt
from src.reconcile import tie_out as _bank_tie_out
from src.reviewer import review_apar as _review_apar
from src.reviewer import review_bank_statement as _review_stmt
from src.reviewer import review_card_rec as _review_card
from src.reviewer import review_tie_out as _review_tie
from src.reviewer import summarize as _review_summarize
from src.smart_match import smart_match as _smart_match

# --- v76: MCP Stage 3 - the audit entry gains
# a "source" ("chat" / "voice"), stamped by
# dispatch_tool from the ToolContext, so an
# order Mira takes on a voice call lands in
# this same log, marked as voice, with the
# same stated reason every entry carries. The
# registry, the fences and the CSV columns
# are unchanged.

AUDIT_KEY = "mira_tool_log"

_TEXT_CAP = 7000
_LIST_CAP = 25


# ------------------------------------------------------------------
# Small helpers
# ------------------------------------------------------------------

def _money(value):
    """1234.5 -> '$1,234.50'; -250.0 -> '-$250.00';
    unreadable -> ''."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    sign = "-" if number < 0 else ""
    return "%s$%s" % (sign, format(abs(number), ",.2f"))


def _records_of(value):
    """Session values come as DataFrames, lists of
    dicts, or {'frame': ...} / {'records': ...} dicts.
    Normalise to a list of plain dicts; [] for anything
    else. Never raises."""
    try:
        if value is None:
            return []
        if isinstance(value, list):
            return [r for r in value if isinstance(r, dict)]
        if isinstance(value, dict):
            if value.get("frame") is not None:
                return _records_of(value.get("frame"))
            if value.get("records") is not None:
                return _records_of(value.get("records"))
            return []
        to_dict = getattr(value, "to_dict", None)
        if to_dict is not None:
            return [r for r in to_dict("records")
                    if isinstance(r, dict)]
    except Exception:
        return []
    return []


def _frame_of(value):
    """The value itself when it is a DataFrame-like
    (has to_dict), else None."""
    try:
        if value is not None and hasattr(value, "to_dict") \
                and hasattr(value, "columns"):
            return value
    except Exception:
        pass
    return None


def _cap(lines, cap=_LIST_CAP):
    """(kept_lines, hidden_count) for an evidence
    list - the text says honestly when lines were
    left out."""
    lines = list(lines or [])
    if len(lines) <= cap:
        return lines, 0
    return lines[:cap], len(lines) - cap


def _finish(text):
    """Cap one tool result's text, with an honest
    note when it was cut."""
    if len(text) <= _TEXT_CAP:
        return text
    return (text[:_TEXT_CAP]
            + "\n[The full result was longer - the "
              "pages show every line; this summary "
              "kept the first part.]")


def _outcome(text, status, input_summary, result_summary,
             payload=None):
    return {
        "text": _finish(text),
        "status": status,
        "input_summary": input_summary,
        "result_summary": result_summary,
        "payload": payload,
    }


def _refusal(text, input_summary, result_summary):
    return _outcome(text, "refused", input_summary,
                    result_summary)


# ------------------------------------------------------------------
# The tool registry (what Mira is told she can call)
# ------------------------------------------------------------------

_REASON = {
    "type": "string",
    "description": (
        "In one short sentence: why you are calling "
        "this tool now - what the user asked for that "
        "this tool does. This reason is written to the "
        "audit log."),
}


def _schema(extra=None, required_extra=()):
    props = {"reason": dict(_REASON)}
    for key, val in (extra or {}).items():
        props[key] = val
    return {
        "type": "object",
        "properties": props,
        "required": ["reason"] + list(required_extra),
    }


TOOL_DEFS = [
    {
        "name": "run_bank_reconciliation",
        "description": (
            "Run the app's bank reconciliation matcher "
            "on the bank statement and GL cash lines in "
            "this session (the statement read on the Bank "
            "Reconciliation page, the GL from the "
            "Month-End Close uploads). Reports matched "
            "lines (Exact and Likely, with the match "
            "confidence), the unmatched lines on both "
            "sides, and the tie-out proof. Read-only: it "
            "changes nothing."),
        "input_schema": _schema(),
    },
    {
        "name": "run_card_reconciliation",
        "description": (
            "Run the app's credit card reconciliation on "
            "the card statement and books records "
            "uploaded in this session. Reports matched "
            "pairs with match scores, statement charges "
            "with no book record (possible unrecorded "
            "charges), book records with no statement "
            "line, and the balance tie-out when the "
            "statement carried balances. Read-only."),
        "input_schema": _schema(),
    },
    {
        "name": "read_this_invoice",
        "description": (
            "Read the invoice photo or PDF the user "
            "attached in this chat panel, using the "
            "app's invoice reader, and report the "
            "extracted vendor, invoice number, dates "
            "and total, flagging anything the reader "
            "was unsure about. Use when the user asks "
            "you to read or extract an attached invoice "
            "(not a receipt)."),
        "input_schema": _schema(),
    },
    {
        "name": "read_this_receipt",
        "description": (
            "Read the receipt photo or PDF the user "
            "attached in this chat panel, using the "
            "app's receipt reader, and report the "
            "extracted vendor, date and total, flagging "
            "anything the reader was unsure about. Use "
            "when the user asks you to read or extract "
            "an attached receipt (not an invoice)."),
        "input_schema": _schema(),
    },
    {
        "name": "check_for_duplicates",
        "description": (
            "Check the session's Accounts Payable data "
            "for duplicate-payment warnings (same "
            "invoice twice, same vendor + amount close "
            "together) and run the anomaly radar over "
            "it (round amounts, weekend postings, "
            "amounts just under approval limits, vendor "
            "spikes, Benford's Law). Warnings only - "
            "nothing is blocked or changed."),
        "input_schema": _schema(),
    },
    {
        "name": "review_this",
        "description": (
            "Send a result to the Reviewer - the app's "
            "independent second pair of eyes - for a "
            "re-check. The target is a result you "
            "produced earlier in this conversation, or "
            "a page run already in the session: "
            "'card_reconciliation', "
            "'bank_reconciliation', 'ap_ar', "
            "'cash_flow', or 'latest' (the most recent "
            "result you produced). The Reviewer only "
            "flags problems; it changes nothing."),
        "input_schema": _schema(
            {"target": {
                "type": "string",
                "enum": ["card_reconciliation",
                         "bank_reconciliation", "ap_ar",
                         "cash_flow", "latest"],
                "description": "Which result to review.",
            }},
            required_extra=("target",)),
    },
    {
        "name": "cash_flow_lookahead",
        "description": (
            "Run the app's cash-flow lookahead (30, 60 "
            "or 90 days) from the session's stored "
            "inputs - the last lookahead run's events, "
            "or AP/AR open items plus the user's manual "
            "entries and opening balance from the "
            "Cash-Flow page. Reports the projected "
            "closing balance, the lowest point and its "
            "date, and any flags. A projection only - "
            "it moves no money."),
        "input_schema": _schema(
            {"horizon_days": {
                "type": "integer",
                "enum": [30, 60, 90],
                "description": ("How far ahead to project "
                                "(default 30)."),
            }}),
    },
    {
        "name": "get_chart_of_accounts",
        "description": (
            "Read the chart of accounts of the "
            "QuickBooks SANDBOX company connected "
            "to this app, through the QuickBooks "
            "MCP server (a real MCP round-trip to a "
            "separate server process - the result "
            "names that server as its source). "
            "Reports account names, types and "
            "balances. Read-only, and sandbox test "
            "data only - never a real company's "
            "books. If QuickBooks is not set up or "
            "not connected, this tool refuses and "
            "says what is missing."),
        "input_schema": _schema(),
    },
    {
        "name": "get_trial_balance",
        "description": (
            "Read the trial balance of the "
            "QuickBooks SANDBOX company connected "
            "to this app, through the QuickBooks "
            "MCP server - per-account debits and "
            "credits from QuickBooks' own "
            "TrialBalance report, with the totals "
            "and whether they tie to $0.00. "
            "Read-only, and sandbox test data "
            "only - never a real company's books. "
            "If QuickBooks is not set up or not "
            "connected, this tool refuses and "
            "says what is missing."),
        "input_schema": _schema({
            "start_date": {
                "type": "string",
                "description": ("Optional period "
                                "start, YYYY-MM-DD."),
            },
            "end_date": {
                "type": "string",
                "description": ("Optional period "
                                "end, YYYY-MM-DD."),
            },
        }),
    },
    {
        "name": "get_customer_balances",
        "description": (
            "Read what customers owe the "
            "QuickBooks SANDBOX company connected "
            "to this app, through the QuickBooks "
            "MCP server (the CustomerBalance "
            "report). Pass a customer name to "
            "answer for just that customer - "
            "'how much does X owe us'. Read-only, "
            "and sandbox test data only. If "
            "QuickBooks is not set up or not "
            "connected, this tool refuses and "
            "says what is missing."),
        "input_schema": _schema({
            "customer": {
                "type": "string",
                "description": ("Optional: only "
                                "answer for the "
                                "customer whose name "
                                "contains this text."),
            },
        }),
    },
    {
        "name": "get_vendor_balances",
        "description": (
            "Read what the QuickBooks SANDBOX "
            "company connected to this app owes "
            "its vendors, through the QuickBooks "
            "MCP server (the VendorBalance "
            "report). Pass a vendor name to "
            "answer for just that vendor - 'how "
            "much do I owe to X'. Read-only, and "
            "sandbox test data only. If "
            "QuickBooks is not set up or not "
            "connected, this tool refuses and "
            "says what is missing."),
        "input_schema": _schema({
            "vendor": {
                "type": "string",
                "description": ("Optional: only "
                                "answer for the "
                                "vendor whose name "
                                "contains this text."),
            },
        }),
    },
    {
        "name": "get_open_invoices",
        "description": (
            "List the open invoices of the "
            "QuickBooks SANDBOX company connected "
            "to this app, through the QuickBooks "
            "MCP server - every invoice with a "
            "balance still owed: document number, "
            "customer, dates, total and balance. "
            "Read-only, and sandbox test data "
            "only. If QuickBooks is not set up or "
            "not connected, this tool refuses and "
            "says what is missing."),
        "input_schema": _schema(),
    },
    {
        "name": "get_open_bills",
        "description": (
            "List the open bills of the QuickBooks "
            "SANDBOX company connected to this "
            "app, through the QuickBooks MCP "
            "server - every bill with a balance "
            "still owed: vendor, dates, total and "
            "balance. Read-only, and sandbox test "
            "data only. If QuickBooks is not set up "
            "or not connected, this tool refuses "
            "and says what is missing."),
        "input_schema": _schema(),
    },
    {
        "name": "get_profit_and_loss",
        "description": (
            "Read the profit and loss of the "
            "QuickBooks SANDBOX company connected "
            "to this app, through the QuickBooks "
            "MCP server - income, expenses and "
            "net income for a period (year to "
            "date by default; pass start_date / "
            "end_date for another period). "
            "Read-only, and sandbox test data "
            "only. If QuickBooks is not set up or "
            "not connected, this tool refuses and "
            "says what is missing."),
        "input_schema": _schema({
            "start_date": {
                "type": "string",
                "description": ("Optional period "
                                "start, YYYY-MM-DD."),
            },
            "end_date": {
                "type": "string",
                "description": ("Optional period "
                                "end, YYYY-MM-DD."),
            },
        }),
    },
    {
        "name": "get_balance_sheet",
        "description": (
            "Read the balance sheet of the "
            "QuickBooks SANDBOX company connected "
            "to this app, through the QuickBooks "
            "MCP server - assets, liabilities and "
            "equity as of today (or a given "
            "end_date). Read-only, and sandbox "
            "test data only. If QuickBooks is not "
            "set up or not connected, this tool "
            "refuses and says what is missing."),
        "input_schema": _schema({
            "end_date": {
                "type": "string",
                "description": ("Optional as-of "
                                "date, YYYY-MM-DD."),
            },
        }),
    },
    {
        "name": "get_cash_flow",
        "description": (
            "Read the cash flow statement of the "
            "QuickBooks SANDBOX company connected "
            "to this app, through the QuickBooks "
            "MCP server - operating, investing "
            "and financing cash flows for a "
            "period (year to date by default). "
            "Read-only, and sandbox test data "
            "only. If QuickBooks is not set up or "
            "not connected, this tool refuses and "
            "says what is missing."),
        "input_schema": _schema({
            "start_date": {
                "type": "string",
                "description": ("Optional period "
                                "start, YYYY-MM-DD."),
            },
            "end_date": {
                "type": "string",
                "description": ("Optional period "
                                "end, YYYY-MM-DD."),
            },
        }),
    },
    {
        "name": "get_ar_aging",
        "description": (
            "Read the receivables aging of the "
            "QuickBooks SANDBOX company connected "
            "to this app, through the QuickBooks "
            "MCP server - per customer, how much "
            "owed is current and how much is "
            "31-60, 61-90 and 91+ days old. "
            "Read-only, and sandbox test data "
            "only. If QuickBooks is not set up or "
            "not connected, this tool refuses and "
            "says what is missing."),
        "input_schema": _schema(),
    },
    {
        "name": "get_ap_aging",
        "description": (
            "Read the payables aging of the "
            "QuickBooks SANDBOX company connected "
            "to this app, through the QuickBooks "
            "MCP server - per vendor, how much "
            "owed is current and how much is "
            "31-60, 61-90 and 91+ days old. "
            "Read-only, and sandbox test data "
            "only. If QuickBooks is not set up or "
            "not connected, this tool refuses and "
            "says what is missing."),
        "input_schema": _schema(),
    },
    {
        "name": "get_recent_transactions",
        "description": (
            "List the recent transactions of the "
            "QuickBooks SANDBOX company connected "
            "to this app, through the QuickBooks "
            "MCP server - newest first, last 90 "
            "days by default, capped at the "
            "requested limit (default 25). "
            "Read-only, and sandbox test data "
            "only. If QuickBooks is not set up or "
            "not connected, this tool refuses and "
            "says what is missing."),
        "input_schema": _schema({
            "limit": {
                "type": "integer",
                "description": ("Optional: how many "
                                "of the newest to "
                                "show (default 25, "
                                "max 100)."),
            },
            "start_date": {
                "type": "string",
                "description": ("Optional period "
                                "start, YYYY-MM-DD."),
            },
            "end_date": {
                "type": "string",
                "description": ("Optional period "
                                "end, YYYY-MM-DD."),
            },
        }),
    },
    {
        "name": "get_account_activity",
        "description": (
            "Read one account's general-ledger "
            "activity in the QuickBooks SANDBOX "
            "company connected to this app, "
            "through the QuickBooks MCP server - "
            "every line posted to the named "
            "account in the period (year to date "
            "by default): dates, types, names, "
            "amounts and the running balance "
            "where the report gives one. "
            "Read-only, and sandbox test data "
            "only. If QuickBooks is not set up or "
            "not connected, this tool refuses and "
            "says what is missing."),
        "input_schema": _schema({
            "account": {
                "type": "string",
                "description": ("The account name "
                                "(or part of it) to "
                                "read activity for."),
            },
            "start_date": {
                "type": "string",
                "description": ("Optional period "
                                "start, YYYY-MM-DD."),
            },
            "end_date": {
                "type": "string",
                "description": ("Optional period "
                                "end, YYYY-MM-DD."),
            },
        }, required_extra=("account",)),
    },
]

TOOL_NAMES = [t["name"] for t in TOOL_DEFS]


# ------------------------------------------------------------------
# The context one conversation's tool calls share
# ------------------------------------------------------------------

class ToolContext:
    """What one ask's tool calls may touch: the app
    session (read-only, except the audit log), the
    panel attachment, and the results produced earlier
    in THIS conversation (so review_this can chain
    onto them). Produced results live here, not in
    the session - a tool run never writes page state."""

    def __init__(self, session=None, attachment=None,
                 user_order=""):
        self.session = session if session is not None else {}
        self.attachment = attachment
        self.user_order = str(user_order or "")
        self.produced = {}
        self.produced_order = []
        # v76: which surface this ask came
        # from - "chat" (the typed panel, the
        # default) or "voice" (a Call Mira
        # call). dispatch_tool stamps it onto
        # the audit entry, so the one shared
        # log says where each order arrived
        # from.
        self.source = "chat"

    def remember(self, kind, payload):
        self.produced[kind] = payload
        if kind in self.produced_order:
            self.produced_order.remove(kind)
        self.produced_order.append(kind)


# ------------------------------------------------------------------
# The audit log
# ------------------------------------------------------------------

_STATUS_WORDS = {
    "ok": "Done",
    "refused": "Refused - outside her fences or the data is not in the session",
    "error": "Error - the tool failed; Mira was told",
}


def record_audit(session, entry):
    """Append one entry to the session's tool log.
    The ONLY session write this layer performs."""
    if session is None:
        return
    try:
        log = session.get(AUDIT_KEY)
        if log is None:
            log = []
            session[AUDIT_KEY] = log
        log.append(entry)
    except Exception:
        pass


def audit_log_csv(session):
    """The tool log as CSV text with plain-English
    headers - the downloadable permanent record."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow([
        "Time", "You asked", "Tool",
        "Why Mira called it", "What went in",
        "Status", "What came back"])
    log = []
    try:
        log = (session or {}).get(AUDIT_KEY) or []
    except Exception:
        log = []
    for entry in log:
        writer.writerow([
            entry.get("time", ""),
            entry.get("user_order", ""),
            entry.get("tool", ""),
            entry.get("reason", ""),
            entry.get("inputs", ""),
            _STATUS_WORDS.get(entry.get("status", ""),
                              entry.get("status", "")),
            entry.get("result", ""),
        ])
    return out.getvalue()


# ------------------------------------------------------------------
# Tool: run_card_reconciliation
# ------------------------------------------------------------------

def _tool_card(ctx, _inputs):
    stmt_data = ctx.session.get("card_stmt") or {}
    books_data = ctx.session.get("card_books") or {}
    stmt = stmt_data.get("records") \
        if isinstance(stmt_data, dict) else None
    books = books_data.get("records") \
        if isinstance(books_data, dict) else None
    if not stmt or not books:
        missing = []
        if not stmt:
            missing.append("the card statement")
        if not books:
            missing.append("the books records")
        verb = "has" if len(missing) == 1 else "have"
        return _refusal(
            "I cannot run the card reconciliation: "
            + " and ".join(missing) + " " + verb
            + " not been uploaded in this session. "
              "Upload both files on the Credit Card "
              "Reconciliation page first, then ask me "
              "again.",
            "card statement: %s; books records: %s"
            % ("present" if stmt else "missing",
               "present" if books else "missing"),
            "Refused - data not in the session.")
    res = _card_match(stmt, books)
    tie = _card_tie_out(stmt, stmt_data.get("opening"),
                        stmt_data.get("closing"))
    pairs = res["pairs"]
    su = res["statement_unmatched"]
    bu = res["book_unmatched"]
    unrecorded = [r for r in su
                  if (r.get("amount") or 0) > 0]
    other_stmt = [r for r in su
                  if (r.get("amount") or 0) <= 0]
    lines = [
        "TOOL RESULT: run_card_reconciliation - the "
        "app's credit card reconciliation engine ran "
        "on the session's uploads.",
        "Sources: card statement (%d lines) and books "
        "records (%d records) uploaded in this session."
        % (len(stmt), len(books)),
        "FINDINGS:",
        "- %d statement line(s) matched a book record."
        % len(pairs),
    ]
    if unrecorded:
        lines.append(
            "- %d statement charge(s) matched NO book "
            "record - possible unrecorded charges:"
            % len(unrecorded))
        for r in unrecorded:
            lines.append(
                "  * %s %s %s"
                % (r.get("date", ""), r.get("description", ""),
                   _money(r.get("amount"))))
    else:
        lines.append(
            "- Every statement charge has a book record "
            "- no unrecorded charges found.")
    if other_stmt:
        lines.append(
            "- %d statement payment/credit line(s) "
            "matched no book record:" % len(other_stmt))
        for r in other_stmt:
            lines.append(
                "  * %s %s %s"
                % (r.get("date", ""), r.get("description", ""),
                   _money(r.get("amount"))))
    if bu:
        lines.append(
            "- %d book record(s) matched no statement "
            "line:" % len(bu))
        for r in bu:
            lines.append(
                "  * %s %s %s"
                % (r.get("date", ""),
                   r.get("description", ""),
                   _money(r.get("amount"))))
    if tie.get("available"):
        lines.append(
            "- Tie-out: opening %s + the statement lines "
            "= computed closing %s; the statement's own "
            "closing balance is %s - %s."
            % (_money(tie.get("opening")),
               _money(tie.get("closing_computed")),
               _money(tie.get("closing_stated")),
               "it ties out exactly"
               if tie.get("ok") else
               "it is off by %s"
               % _money(abs(tie.get("difference") or 0))))
    else:
        lines.append(
            "- The statement file carried no opening/"
            "closing balances, so the balance tie-out "
            "could not be checked - the line matching "
            "still stands.")
    lines.append("EVIDENCE - the matched pairs "
                 "(statement = book, with the engine's "
                 "match score out of 100):")
    kept, hidden = _cap([
        "- %s %s %s = %s %s (score %s)"
        % ((p.get("statement") or {}).get("date", ""),
           (p.get("statement") or {}).get("description", ""),
           _money((p.get("statement") or {}).get("amount")),
           (p.get("book") or {}).get("description", ""),
           _money((p.get("book") or {}).get("amount")),
           p.get("score")) for p in pairs])
    lines += kept
    if hidden:
        lines.append("- ... and %d more pair(s) - the "
                     "Credit Card page shows them all."
                     % hidden)
    lines.append(
        "Nothing was posted or changed - this is a "
        "report for the accountant to decide on.")
    summary = ("%d pair(s) matched; %d possible "
               "unrecorded charge(s); tie-out %s."
               % (len(pairs), len(unrecorded),
                  "exact" if tie.get("ok") else
                  ("unavailable" if not tie.get("available")
                   else "off by %s"
                   % _money(abs(tie.get("difference")
                                or 0)))))
    payload = {"kind": "card_reconciliation",
               "pairs": pairs, "statement": stmt,
               "books": books, "tie_out": tie}
    ctx.remember("card_reconciliation", payload)
    return _outcome(
        "\n".join(lines), "ok",
        "card statement: %d lines; books: %d records "
        "(session uploads)" % (len(stmt), len(books)),
        summary, payload)


# ------------------------------------------------------------------
# Tool: run_bank_reconciliation
# ------------------------------------------------------------------

def _norm_bank_frame(frame):
    """A statement frame (date/description/amount) in
    the shape src.clean.load_bank produces: parsed
    dates, upper-case descriptions, amounts rounded
    to the cent. None when unreadable."""
    import pandas as pd

    df = frame.copy()
    df.columns = [str(c).strip().lower() for c in df.columns]
    if not {"date", "description", "amount"}.issubset(
            df.columns):
        return None
    df = df[["date", "description", "amount"]].copy()
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["amount"] = pd.to_numeric(df["amount"], errors="coerce")
    df = df.dropna(subset=["date", "amount"])
    df["description"] = (df["description"].astype(str)
                         .str.strip().str.upper())
    df["amount"] = df["amount"].round(2)
    return df.reset_index(drop=True)


def _norm_gl_frame(frame):
    """A GL frame (date/description/debit/credit) in
    the shape src.clean.load_gl produces: amount =
    debit - credit. None when unreadable."""
    import pandas as pd

    df = frame.copy()
    df.columns = [str(c).strip().lower() for c in df.columns]
    if not {"date", "description"}.issubset(df.columns):
        return None
    for col in ("debit", "credit"):
        if col not in df.columns:
            df[col] = 0
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df["debit"] = pd.to_numeric(df["debit"], errors="coerce").fillna(0)
    df["credit"] = pd.to_numeric(df["credit"], errors="coerce").fillna(0)
    df = df.dropna(subset=["date"])
    df["description"] = (df["description"].astype(str)
                         .str.strip().str.upper())
    df["amount"] = (df["debit"] - df["credit"]).round(2)
    return df[["date", "description", "amount"]].reset_index(drop=True)


def _bank_sources(ctx):
    """(bank_df, gl_df, source_notes) from the
    session only - plus, when a Month-End Close run
    happened in this session, the app's own working
    files that run wrote (read through the app's own
    loaders, read-only)."""
    notes = []
    bank = None
    gl = None
    stmt = ctx.session.get("stmt_result") or {}
    frame = stmt.get("frame") if isinstance(stmt, dict) else None
    if frame is not None and len(frame):
        bank = _norm_bank_frame(frame)
        if bank is not None and len(bank):
            notes.append(
                "bank: the statement read on the Bank "
                "Reconciliation page (%d lines)" % len(bank))
        else:
            bank = None
    flex_gl = ctx.session.get("topflex_gl") or {}
    gframe = flex_gl.get("frame") \
        if isinstance(flex_gl, dict) else None
    if gframe is not None and len(gframe):
        gl = _norm_gl_frame(gframe)
        if gl is not None and len(gl):
            notes.append(
                "GL: the GL file uploaded on the "
                "Month-End Close page (%d lines)" % len(gl))
        else:
            gl = None
    if (bank is None or gl is None) \
            and ctx.session.get("result"):
        import os as _os

        if bank is None and _os.path.exists("data/bank.csv"):
            try:
                bank = _load_bank("data/bank.csv")
                notes.append(
                    "bank: the bank file from this "
                    "session's Month-End Close run "
                    "(%d lines)" % len(bank))
            except Exception:
                bank = None
        if gl is None and _os.path.exists("data/gl_cash.csv"):
            try:
                gl = _load_gl("data/gl_cash.csv")
                notes.append(
                    "GL: the GL file from this session's "
                    "Month-End Close run (%d lines)"
                    % len(gl))
            except Exception:
                gl = None
    return bank, gl, notes


def _tool_bank(ctx, _inputs):
    bank, gl, notes = _bank_sources(ctx)
    if bank is None or gl is None:
        missing = []
        if bank is None:
            missing.append("a bank statement (read one "
                           "on the Bank Reconciliation "
                           "page, or run Month-End Close)")
        if gl is None:
            missing.append("the GL cash lines (upload "
                           "the GL file on the Month-End "
                           "Close page)")
        return _refusal(
            "I cannot run the bank reconciliation - "
            "this session does not have "
            + " and ".join(missing) + " yet.",
            "bank lines: %s; GL lines: %s"
            % ("present" if bank is not None else "missing",
               "present" if gl is not None else "missing"),
            "Refused - data not in the session.")
    matched, unmatched_bank, unmatched_gl = _smart_match(
        bank, gl)
    proof = _bank_tie_out(bank, gl, unmatched_bank,
                          unmatched_gl)
    exact = likely = 0
    if len(matched):
        exact = int((matched["match_type"] == "Exact").sum())
        likely = int((matched["match_type"] == "Likely").sum())
    unexplained = 0.0
    try:
        unexplained = float(proof["amount"].iloc[-1])
    except Exception:
        pass
    lines = [
        "TOOL RESULT: run_bank_reconciliation - the "
        "app's bank matcher (smart_match) and tie-out "
        "ran on this session's lines.",
        "Sources: " + "; ".join(notes) + ".",
        "FINDINGS:",
        "- %d line(s) matched: %d Exact (same date and "
        "amount - confidence 100) and %d Likely (same "
        "amount, close dates, similar descriptions)."
        % (len(matched), exact, likely),
        "- %d bank line(s) and %d GL line(s) matched "
        "nothing." % (len(unmatched_bank), len(unmatched_gl)),
        "- Tie-out: bank total %s, GL total %s; the "
        "unmatched items explain the whole difference "
        "- unexplained difference %s (must be 0)."
        % (_money(float(proof["amount"].iloc[0])),
           _money(float(proof["amount"].iloc[1])),
           _money(unexplained)),
    ]
    if len(unmatched_bank):
        lines.append("EVIDENCE - unmatched bank lines:")
        kept, hidden = _cap([
            "- %s %s %s"
            % (r["date"].date() if hasattr(r["date"], "date")
               else r["date"], r["description"],
               _money(r["amount"]))
            for _, r in unmatched_bank.iterrows()])
        lines += kept
        if hidden:
            lines.append("- ... and %d more - the pages "
                         "show them all." % hidden)
    if len(unmatched_gl):
        lines.append("EVIDENCE - unmatched GL lines:")
        kept, hidden = _cap([
            "- %s %s %s"
            % (r["date"].date() if hasattr(r["date"], "date")
               else r["date"], r["description"],
               _money(r["amount"]))
            for _, r in unmatched_gl.iterrows()])
        lines += kept
        if hidden:
            lines.append("- ... and %d more - the pages "
                         "show them all." % hidden)
    if likely:
        lines.append("EVIDENCE - the Likely matches "
                     "(with the engine's confidence):")
        kept, hidden = _cap([
            "- %s %s = GL %s (confidence %s - %s)"
            % (r["description_bank"], _money(r["amount"]),
               r["description_gl"], r["confidence"],
               r["reason"])
            for _, r in matched[
                matched["match_type"] == "Likely"].iterrows()])
        lines += kept
        if hidden:
            lines.append("- ... and %d more." % hidden)
    lines.append(
        "Nothing was posted or changed - this is a "
        "report for the accountant to decide on.")
    summary = ("%d matched (%d Exact, %d Likely); %d + "
               "%d unmatched; unexplained difference %s."
               % (len(matched), exact, likely,
                  len(unmatched_bank), len(unmatched_gl),
                  _money(unexplained)))
    payload = {"kind": "bank_reconciliation",
               "proof": proof,
               "bank_records": bank.to_dict("records"),
               "matched": matched,
               "unmatched_bank": unmatched_bank,
               "unmatched_gl": unmatched_gl}
    ctx.remember("bank_reconciliation", payload)
    return _outcome(
        "\n".join(lines), "ok",
        "; ".join(notes), summary, payload)


# ------------------------------------------------------------------
# Tools: read_this_invoice / read_this_receipt
# ------------------------------------------------------------------

def _tool_read(ctx, _inputs, kind):
    label = "invoice" if kind == "invoice" else "receipt"
    att = ctx.attachment
    if not att:
        article = "an" if kind == "invoice" else "a"
        return _refusal(
            "I cannot read %s %s - no file is attached "
            "in this chat panel. Attach the %s photo or "
            "PDF here first, then ask me again."
            % (article, label, label),
            "attachment: none",
            "Refused - no panel attachment.")
    att_kind = str(att.get("kind") or "")
    if att_kind == "csv_text":
        return _refusal(
            "The attached file (%s) is a CSV. The %s "
            "reader reads photos and PDFs; a CSV's "
            "contents are already in front of me as "
            "text - ask me about its contents instead, "
            "or attach the %s as a photo or PDF."
            % (att.get("name", "file"), label, label),
            "attachment: %s (CSV text)"
            % att.get("name", "file"),
            "Refused - the reader does not read CSVs.")
    if att_kind not in ("image", "pdf"):
        return _refusal(
            "The attached file (%s) is not a photo or "
            "PDF I can send to the %s reader."
            % (att.get("name", "file"), label),
            "attachment: %s (kind %s)"
            % (att.get("name", "file"), att_kind),
            "Refused - unsupported attachment kind.")
    try:
        data = base64.b64decode(att.get("data_b64") or "")
    except Exception:
        data = b""
    if not data:
        return _refusal(
            "The attached file (%s) arrived empty - I "
            "have no bytes to read. Attach it again."
            % att.get("name", "file"),
            "attachment: %s (empty)"
            % att.get("name", "file"),
            "Refused - the attachment is empty.")
    extractor = _extract_invoice if kind == "invoice" \
        else _extract_receipt
    frame, error = extractor(data)
    if error:
        return _outcome(
            "The %s reader could not read %s: %s"
            % (label, att.get("name", "the file"), error),
            "error",
            "attachment: %s (%s)"
            % (att.get("name", "file"), att_kind),
            "The reader failed: %s" % error)
    rows = frame.to_dict("records") \
        if frame is not None else []
    if not rows:
        return _outcome(
            "The %s reader read %s but found no %s "
            "details in it. A clearer, straight-on "
            "photo in good light usually helps."
            % (label, att.get("name", "the file"), label),
            "ok",
            "attachment: %s (%s)"
            % (att.get("name", "file"), att_kind),
            "Reader returned no rows.")
    row = rows[0]
    lines = [
        "TOOL RESULT: read_this_%s - the app's %s "
        "reader extracted this from the attached file "
        "%s." % (kind, label, att.get("name", "file")),
        "FINDINGS:",
    ]
    bits = []
    for key, word in (("vendor", "Vendor"),
                      ("invoice_no", "Invoice number"),
                      ("date", "Date"),
                      ("due_date", "Due date"),
                      ("total", "Total"),
                      ("tax", "Tax"),
                      ("description", "Description")):
        val = row.get(key)
        if val not in (None, ""):
            if key in ("total", "tax"):
                val = _money(val) or val
            bits.append("- %s: %s" % (word, val))
    lines += bits
    confidence = str(row.get("confidence") or "")
    if confidence.lower() == "unsure":
        lines.append(
            "- Confidence: the reader marked this "
            "UNSURE - some characters may be misread. "
            "Check the total and dates against the "
            "paper %s before using them." % label)
    elif confidence:
        lines.append(
            "- Confidence: the reader was sure about "
            "this read.")
    lines.append(
        "This is a draft extraction - the accountant "
        "checks it against the original before "
        "anything is recorded.")
    summary = ("%s read: vendor %s, total %s%s."
               % (label.capitalize(),
                  row.get("vendor") or "?",
                  _money(row.get("total")) or "?",
                  ", reader UNSURE"
                  if confidence.lower() == "unsure"
                  else ""))
    return _outcome(
        "\n".join(lines), "ok",
        "attachment: %s (%s)"
        % (att.get("name", "file"), att_kind),
        summary)


# ------------------------------------------------------------------
# Tool: check_for_duplicates
# ------------------------------------------------------------------

def _dup_records(frame_records, kind):
    """Bill/payment records in the duplicates
    engine's shape - the same mapping the AP/AR
    page itself uses (v42)."""
    recs = []
    for i, row in enumerate(frame_records):
        recs.append({
            "vendor": (row.get("party") or row.get("vendor")
                       or row.get("name") or ""),
            "amount": (row.get("amount")
                       if row.get("amount") is not None
                       else row.get("invoice_amount")),
            "date": (row.get("date")
                     or row.get("invoice_date")
                     or row.get("bill_date")),
            "invoice_no": (row.get("invoice_no")
                           or row.get("invoice")
                           or row.get("invoice_number") or "")
                          if kind == "bill" else "",
            "ref": ("Bill" if kind == "bill" else "Payment")
                   + " (row " + str(i + 2) + ")",
        })
    return recs


def _tool_duplicates(ctx, _inputs):
    apar = ctx.session.get("apar_result") or {}
    bills_src = apar.get("bills")
    if not bills_src:
        bills_src = _records_of(apar.get("detail"))
    if not bills_src:
        flex = ctx.session.get("topflex_bills") or {}
        bills_src = _records_of(flex)
    payments_src = apar.get("payments")
    if not payments_src:
        payments_src = _records_of(apar.get("unmatched"))
    if not payments_src:
        flex = ctx.session.get("topflex_payments") or {}
        payments_src = _records_of(flex)
    if not bills_src and not payments_src:
        return _refusal(
            "I cannot check for duplicates - there is "
            "no Accounts Payable data in this session "
            "yet. Run the AP/AR page with a bills file "
            "first, then ask me again.",
            "AP bills: none; AP payments: none",
            "Refused - data not in the session.")
    warnings = []
    if bills_src:
        warnings += _dup_find(_dup_records(bills_src, "bill"))
    if payments_src:
        warnings += _dup_find(
            _dup_records(payments_src, "payment"))
    radar_records = []
    detail = _records_of(apar.get("detail"))
    for rec in detail:
        radar_records.append({
            "date": rec.get("date"),
            "vendor": rec.get("party"),
            "amount": rec.get("invoice_amount"),
        })
    for rec in _records_of(apar.get("unmatched")):
        radar_records.append({
            "date": rec.get("date"),
            "vendor": rec.get("party"),
            "amount": rec.get("amount"),
        })
    if not radar_records:
        for rec in bills_src or []:
            radar_records.append({
                "date": rec.get("date"),
                "vendor": (rec.get("party")
                           or rec.get("vendor")),
                "amount": (rec.get("amount")
                           if rec.get("amount") is not None
                           else rec.get("invoice_amount")),
            })
    findings = scan_transactions(radar_records) \
        if radar_records else []
    problems = [f for f in findings
                if f.get("level") == "problem"]
    prob_n, note_n = _radar_summarize(findings)
    lines = [
        "TOOL RESULT: check_for_duplicates - the "
        "app's duplicate-payment checks (v42) and "
        "anomaly radar (v56) ran over this session's "
        "AP data.",
        "Sources: %d bill record(s) and %d payment "
        "record(s) from the AP/AR run in this session."
        % (len(bills_src or []), len(payments_src or [])),
        "FINDINGS:",
    ]
    if warnings:
        lines.append(
            "- %d duplicate-payment warning(s):"
            % len(warnings))
        for w in warnings:
            lines.append(
                "  * [%s] %s"
                % (w.get("level", ""), w.get("message", "")))
    else:
        lines.append(
            "- No duplicate-payment warnings: no "
            "invoice number repeats for a vendor, and "
            "no vendor was charged the same amount "
            "twice within 7 days.")
    if problems:
        lines.append(
            "- Anomaly radar: %d problem-level "
            "pattern(s) (%d note(s) besides):"
            % (prob_n, note_n))
        kept, hidden = _cap([
            "  * [%s attention] %s Evidence: %s Why "
            "this matters: %s"
            % (f.get("attention", ""), f.get("message", ""),
               f.get("evidence", ""), f.get("why", ""))
            for f in problems], cap=8)
        lines += kept
        if hidden:
            lines.append(
                "  * ... and %d more problem pattern(s) "
                "- the AP/AR page's radar shows them all."
                % hidden)
    elif findings:
        lines.append(
            "- Anomaly radar: no problem-level "
            "patterns; %d note(s) only." % note_n)
    else:
        lines.append(
            "- Anomaly radar: no patterns found in "
            "this data.")
    lines.append(
        "Warnings only - nothing was blocked, deleted "
        "or changed. A warning can be a genuine repeat "
        "payment; the accountant decides.")
    summary = ("%d duplicate warning(s); radar: %d "
               "problem(s), %d note(s)."
               % (len(warnings), prob_n, note_n))
    return _outcome(
        "\n".join(lines), "ok",
        "bills: %d records; payments: %d records "
        "(session AP/AR data)"
        % (len(bills_src or []), len(payments_src or [])),
        summary)


# ------------------------------------------------------------------
# Tool: review_this
# ------------------------------------------------------------------

def _findings_text(findings, what):
    problems, notes = _review_summarize(findings)
    lines = [
        "TOOL RESULT: review_this - the Reviewer "
        "independently re-checked %s." % what,
        "FINDINGS:",
    ]
    if problems:
        lines.append(
            "- The Reviewer found %d problem(s):"
            % problems)
        for f in findings:
            if f.get("level") == "problem":
                lines.append("  * %s" % f.get("message", ""))
    else:
        lines.append(
            "- The Reviewer found NO problems - every "
            "check it re-ran verified clean.")
    note_msgs = [f.get("message", "") for f in findings
                 if f.get("level") != "problem"]
    if note_msgs:
        lines.append("- Notes (%d):" % len(note_msgs))
        kept, hidden = _cap(["  * %s" % m for m in note_msgs],
                            cap=10)
        lines += kept
        if hidden:
            lines.append("  * ... and %d more note(s)."
                         % hidden)
    lines.append(
        "The Reviewer only flags - it changes "
        "nothing; the accountant decides.")
    summary = ("Reviewer: %d problem(s), %d note(s) on "
               "%s." % (problems, notes, what))
    return lines, summary


def _tool_review(ctx, inputs):
    target = str(inputs.get("target") or "latest")
    if target == "latest":
        if not ctx.produced_order:
            return _refusal(
                "There is no result from this "
                "conversation for the Reviewer to "
                "re-check yet. Ask me to run a "
                "reconciliation or another tool first, "
                "or name a page result (card "
                "reconciliation, bank reconciliation, "
                "AP/AR, cash flow).",
                "target: latest (nothing produced yet)",
                "Refused - nothing to review.")
        target = ctx.produced_order[-1]
    if target == "card_reconciliation":
        payload = ctx.produced.get("card_reconciliation")
        if payload is None:
            card = ctx.session.get("card_result")
            if card:
                payload = {
                    "kind": "card_reconciliation",
                    "pairs": card.get("pairs") or [],
                    "statement": card.get("statement") or [],
                    "books": card.get("books") or [],
                    "tie_out": card.get("tie_out"),
                }
        if payload is None:
            return _refusal(
                "There is no card reconciliation result "
                "to review - run one first (here, or on "
                "the Credit Card page).",
                "target: card_reconciliation (absent)",
                "Refused - nothing to review.")
        findings = _review_card(
            payload.get("pairs") or [],
            payload.get("statement") or [],
            payload.get("books") or [],
            payload.get("tie_out"))
        lines, summary = _findings_text(
            findings, "the card reconciliation")
        return _outcome("\n".join(lines), "ok",
                        "target: card reconciliation "
                        "(%d pairs)"
                        % len(payload.get("pairs") or []),
                        summary)
    if target == "bank_reconciliation":
        payload = ctx.produced.get("bank_reconciliation")
        proof = None
        bank_records = None
        if payload is not None:
            proof = payload.get("proof")
            bank_records = payload.get("bank_records")
        else:
            result = ctx.session.get("result") or {}
            proof = result.get("proof") \
                if isinstance(result, dict) else None
        if proof is None:
            return _refusal(
                "There is no bank reconciliation "
                "result to review - run one first "
                "(here, or on the Month-End Close "
                "page).",
                "target: bank_reconciliation (absent)",
                "Refused - nothing to review.")
        proof_records = _records_of(proof)
        findings = _review_tie(proof_records)
        if bank_records:
            findings = findings + _review_stmt(bank_records)
        lines, summary = _findings_text(
            findings, "the bank reconciliation tie-out")
        return _outcome("\n".join(lines), "ok",
                        "target: bank reconciliation "
                        "tie-out (%d proof lines)"
                        % len(proof_records),
                        summary)
    if target == "ap_ar":
        apar = ctx.session.get("apar_result") or {}
        detail = _records_of(apar.get("detail"))
        if not detail:
            return _refusal(
                "There is no AP/AR result to review - "
                "run the AP/AR page first.",
                "target: ap_ar (absent)",
                "Refused - nothing to review.")
        findings = _review_apar(
            detail, _records_of(apar.get("unmatched")))
        lines, summary = _findings_text(
            findings, "the AP/AR reconciliation")
        return _outcome("\n".join(lines), "ok",
                        "target: AP/AR (%d rows)"
                        % len(detail), summary)
    if target == "cash_flow":
        payload = ctx.produced.get("cash_flow")
        cf = payload or ctx.session.get("cf_result") or {}
        projection = cf.get("projection") \
            if isinstance(cf, dict) else None
        if not projection:
            return _refusal(
                "There is no cash-flow projection to "
                "review - run the lookahead first "
                "(here, or on the Cash-Flow page).",
                "target: cash_flow (absent)",
                "Refused - nothing to review.")
        findings = _cf_review(
            cf.get("opening_cents") or 0,
            cf.get("events") or [], projection,
            cf.get("skipped") or 0)
        lines, summary = _findings_text(
            findings, "the cash-flow projection")
        return _outcome("\n".join(lines), "ok",
                        "target: cash-flow projection",
                        summary)
    return _refusal(
        "I do not have a Reviewer target called '%s'. "
        "The targets are: card_reconciliation, "
        "bank_reconciliation, ap_ar, cash_flow, latest."
        % target,
        "target: %s (unknown)" % target,
        "Refused - unknown review target.")


# ------------------------------------------------------------------
# Tool: cash_flow_lookahead
# ------------------------------------------------------------------

def _tool_cashflow(ctx, inputs):
    horizon = inputs.get("horizon_days") or 30
    if horizon not in (30, 60, 90):
        horizon = 30
    cf = ctx.session.get("cf_result") or {}
    events = None
    opening = None
    start = None
    source = ""
    if cf.get("events") is not None \
            and cf.get("opening_cents") is not None:
        events = list(cf.get("events") or [])
        opening = cf.get("opening_cents")
        proj0 = cf.get("projection") or {}
        start = proj0.get("start") or date.today()
        source = ("the inputs stored from the last "
                  "Cash-Flow Lookahead run in this "
                  "session")
    else:
        built = []
        skipped = 0
        apar = ctx.session.get("apar_result") or {}
        open_recs = _records_of(apar.get("open"))
        if open_recs:
            side = str(ctx.session.get("apar_side") or "")
            if not side:
                return _refusal(
                    "I can build the lookahead from "
                    "your AP/AR open items, but this "
                    "session does not record whether "
                    "they are payable or receivable - "
                    "open the AP/AR page once so the "
                    "side is set, or run the Cash-Flow "
                    "page, then ask me again.",
                    "open items present; side unknown",
                    "Refused - the AP/AR side is not "
                    "recorded in this session.")
            kind = "in" if side == "Accounts Receivable" \
                else "out"
            evs, sk = _cf_events_open(
                open_recs, kind, 30, date.today())
            built += evs
            skipped += sk
        manual = ctx.session.get("cf_manual")
        if manual is not None:
            evs, sk = _cf_events_manual(_records_of(manual))
            built += evs
            skipped += sk
        raw_opening = ctx.session.get("cf_opening")
        if raw_opening is None:
            return _refusal(
                "I cannot run the lookahead - I do "
                "not know the opening balance in this "
                "session, and I will not guess one. "
                "Run the Cash-Flow Lookahead page once "
                "(it stores its inputs here), then ask "
                "me again.",
                "events available: %d; opening balance: "
                "unknown" % len(built),
                "Refused - opening balance not in the "
                "session.")
        opening = _cf_parse_cents(raw_opening)
        if opening is None:
            opening = 0
        events = built
        start = ctx.session.get("cf_start") \
            or date.today()
        if hasattr(start, "date") and not isinstance(
                start, date):
            start = start.date()
        source = ("AP/AR open items and manual entries "
                  "in this session (%d events, %d "
                  "skipped as unreadable)"
                  % (len(events), skipped))
    proj = _cf_project(opening, events, start, horizon)
    lowest = proj.get("lowest") or {}
    lines = [
        "TOOL RESULT: cash_flow_lookahead - the "
        "app's cash-flow engine projected %d days "
        "from %s." % (horizon, start),
        "Sources: %s." % source,
        "FINDINGS:",
        "- Opening balance: %s."
        % _cf_money(proj.get("opening_cents") or 0),
        "- Projected closing on %s: %s."
        % (proj.get("end"),
           _cf_money(proj.get("closing_cents") or 0)),
        "- Money in: %s; money out: %s (from %d dated "
        "events inside the window)."
        % (_cf_money(proj.get("total_in_cents") or 0),
           _cf_money(proj.get("total_out_cents") or 0),
           proj.get("events_used") or 0),
        "- Lowest projected balance: %s on %s."
        % (_cf_money(lowest.get("amount_cents") or 0),
           lowest.get("date")),
    ]
    for flag in (proj.get("flags") or [])[:5]:
        lines.append("- Flag: %s" % flag.get("message", ""))
    lines.append(
        "A projection, not a promise - it assumes the "
        "expected dates hold. It moves no money and "
        "changes nothing.")
    summary = ("Closing %s on %s; lowest %s on %s."
               % (_cf_money(proj.get("closing_cents") or 0),
                  proj.get("end"),
                  _cf_money(lowest.get("amount_cents")
                            or 0),
                  lowest.get("date")))
    payload = {"kind": "cash_flow", "projection": proj,
               "events": events, "opening_cents": opening,
               "skipped": 0}
    ctx.remember("cash_flow", payload)
    return _outcome(
        "\n".join(lines), "ok",
        "opening %s; %d events; horizon %d days"
        % (_cf_money(opening or 0), len(events), horizon),
        summary, payload)



# ------------------------------------------------------------------
# Tools: the QuickBooks reads (via the QuickBooks MCP server)
# ------------------------------------------------------------------

_QB_TOOL_LABEL = ("get_chart_of_accounts "
                  "(via QuickBooks MCP server (sandbox))")

# What each QuickBooks tool reads, in the two
# refusal sentences' own words: (the "cannot read
# X" form, the "there is no X" form). The chart's
# pair is v73's original wording, kept word for
# word - v77 generalises the ONE dispatch the
# chart tool proved, it does not fork it twelve
# times.
_QB_READS = {
    "get_chart_of_accounts": ("a chart of accounts",
                              "chart of accounts"),
    "get_trial_balance": ("a trial balance",
                          "trial balance"),
    "get_customer_balances": ("customer balances",
                              "customer balances"),
    "get_vendor_balances": ("vendor balances",
                            "vendor balances"),
    "get_open_invoices": ("the open invoices",
                          "open invoice list"),
    "get_open_bills": ("the open bills",
                       "open bill list"),
    "get_profit_and_loss": ("the profit and loss",
                            "profit and loss"),
    "get_balance_sheet": ("the balance sheet",
                          "balance sheet"),
    "get_cash_flow": ("the cash flow statement",
                      "cash flow statement"),
    "get_ar_aging": ("the receivables aging",
                     "receivables aging"),
    "get_ap_aging": ("the payables aging",
                     "payables aging"),
    "get_recent_transactions": ("recent transactions",
                                "list of recent "
                                "transactions"),
    "get_account_activity": ("account activity",
                             "account activity"),
}


def _qb_label(name):
    return "%s (via QuickBooks MCP server (sandbox))" % name


def _tool_qb(ctx, inputs, name):
    """Every QuickBooks read, through the Stage 2
    plug: the data is NOT read by an in-app engine -
    it comes from the separate QuickBooks MCP server
    process over the protocol (src.mcp_client ->
    src.qb_mcp_server), which reads the sandbox
    company. Fences: not set up -> refuse; set up
    but not connected -> refuse; the server itself
    offers no write tool at all. Every outcome
    carries the server label into the audit log.
    v77: this is _tool_qb_coa generalised - the
    chart tool runs through this same body with
    name='get_chart_of_accounts' and no arguments,
    and its texts are the originals."""
    label = _qb_label(name)
    read_form, have_form = _QB_READS.get(
        name, ("that", "that"))
    args = {k: v for k, v in (inputs or {}).items()
            if v is not None and v != ""}
    if not ctx.session.get("qb_configured"):
        outcome = _refusal(
            "QuickBooks sandbox is not set up yet, "
            "so I cannot read %s. "
            "The app owner has not added the Intuit "
            "sandbox keys (QB_CLIENT_ID, "
            "QB_CLIENT_SECRET, QB_REDIRECT_URI) to "
            "the app's Secrets - the Settings page "
            "shows exactly what is missing. My "
            "other tools still work on the data in "
            "this session." % read_form,
            "QuickBooks MCP server (sandbox): not set up",
            "Refused - QuickBooks sandbox is not "
            "set up yet.")
        outcome["tool_label"] = label
        return outcome
    conn = ctx.session.get("qb_connection") or {}
    client = ctx.session.get("qb_client") or {}
    if not conn.get("access_token") \
            or not conn.get("realm_id") \
            or not client.get("client_id"):
        outcome = _refusal(
            "QuickBooks sandbox is not connected "
            "yet, so there is no %s "
            "for me to read. Use 'Connect QuickBooks "
            "(sandbox)' on the Settings page - it "
            "takes you to Intuit's sandbox sign-in "
            "and brings you back connected. My "
            "other tools still work." % have_form,
            "QuickBooks MCP server (sandbox): not connected",
            "Refused - QuickBooks sandbox is not "
            "connected yet.")
        outcome["tool_label"] = label
        return outcome
    from src.mcp_client import MCPError, run_mcp_tool

    qb_env = {
        "QB_CLIENT_ID": client.get("client_id", ""),
        "QB_CLIENT_SECRET": client.get("client_secret", ""),
        "QB_ACCESS_TOKEN": conn.get("access_token", ""),
        "QB_REFRESH_TOKEN": conn.get("refresh_token", ""),
        "QB_REALM_ID": conn.get("realm_id", ""),
    }
    input_summary = ("QuickBooks MCP server (sandbox), "
                     "realm %s" % conn.get("realm_id", ""))
    if args:
        input_summary += "; " + "; ".join(
            "%s=%s" % (k, args[k]) for k in sorted(args))
    try:
        result, _transcript = run_mcp_tool(
            name, args, qb_env)
    except MCPError as exc:
        outcome = _outcome(
            "The QuickBooks MCP server round-trip "
            "failed: %s Nothing was changed. You "
            "can reconnect QuickBooks (sandbox) on "
            "the Settings page and ask me again."
            % str(exc)[:300],
            "error",
            input_summary,
            "Error: %s" % str(exc)[:200])
        outcome["tool_label"] = label
        return outcome
    structured = result.get("structuredContent") or {}
    update = structured.get("qb_token_update")
    if update:
        # Intuit rotated the tokens during the
        # read - keep the session's pair current.
        # Connection state only; never page state.
        conn["access_token"] = update.get(
            "access_token", conn.get("access_token"))
        if update.get("refresh_token"):
            conn["refresh_token"] = update["refresh_token"]
        ctx.session["qb_connection"] = conn
    texts = [block.get("text", "")
             for block in result.get("content") or []
             if isinstance(block, dict)
             and block.get("type") == "text"]
    text = "\n".join(t for t in texts if t)
    if result.get("isError"):
        outcome = _outcome(
            text or "The QuickBooks MCP server "
                    "reported an error.",
            "error",
            input_summary,
            "Error from the QuickBooks MCP server "
            "(sandbox).")
        outcome["tool_label"] = label
        return outcome
    summary = structured.get("summary")
    if not summary:
        accounts = structured.get("accounts") or []
        if accounts:
            summary = ("%d account(s) read via "
                       "QuickBooks MCP server (sandbox)."
                       % len(accounts))
        else:
            summary = ("%s read via QuickBooks MCP "
                       "server (sandbox)." % name)
    outcome = _outcome(
        text,
        "ok",
        input_summary,
        summary)
    outcome["tool_label"] = label
    return outcome


def _qb_tool(name):
    """Bind one QuickBooks tool name to the shared
    dispatch body (the _TOOLS map below)."""
    def run(ctx, inputs):
        return _tool_qb(ctx, inputs, name)
    return run


# ------------------------------------------------------------------
# Dispatch - the fence gate every call passes through
# ------------------------------------------------------------------

_TOOLS = {
    "run_bank_reconciliation": _tool_bank,
    "run_card_reconciliation": _tool_card,
    "read_this_invoice": lambda ctx, inp: _tool_read(
        ctx, inp, "invoice"),
    "read_this_receipt": lambda ctx, inp: _tool_read(
        ctx, inp, "receipt"),
    "check_for_duplicates": _tool_duplicates,
    "review_this": _tool_review,
    "cash_flow_lookahead": _tool_cashflow,
    "get_chart_of_accounts": _qb_tool("get_chart_of_accounts"),
    "get_trial_balance": _qb_tool("get_trial_balance"),
    "get_customer_balances": _qb_tool("get_customer_balances"),
    "get_vendor_balances": _qb_tool("get_vendor_balances"),
    "get_open_invoices": _qb_tool("get_open_invoices"),
    "get_open_bills": _qb_tool("get_open_bills"),
    "get_profit_and_loss": _qb_tool("get_profit_and_loss"),
    "get_balance_sheet": _qb_tool("get_balance_sheet"),
    "get_cash_flow": _qb_tool("get_cash_flow"),
    "get_ar_aging": _qb_tool("get_ar_aging"),
    "get_ap_aging": _qb_tool("get_ap_aging"),
    "get_recent_transactions": _qb_tool("get_recent_transactions"),
    "get_account_activity": _qb_tool("get_account_activity"),
}


def dispatch_tool(name, tool_input, ctx):
    """Run one tool call through the fence and into
    the audit log. Returns the outcome dict (text /
    status / summaries). Never raises: a tool that
    fails comes back as an error outcome, and every
    outcome - done, refused, error - is logged
    exactly once."""
    inputs = dict(tool_input or {})
    reason = str(inputs.pop("reason", "") or "").strip()
    fn = _TOOLS.get(name)
    if fn is None:
        outcome = _refusal(
            "There is no tool called '%s' inside my "
            "fences. My tools are: %s. I cannot reach "
            "for anything outside them - if one of "
            "these does what you need, ask for it by "
            "name." % (name, ", ".join(TOOL_NAMES)),
            "unknown tool name",
            "Refused - no such tool inside the fences.")
    else:
        try:
            outcome = fn(ctx, inputs)
        except Exception as exc:  # a tool must never
            # crash the conversation
            outcome = _outcome(
                "The %s tool hit a problem and stopped: "
                "%s. Nothing was changed. The pages "
                "themselves still work - you can run "
                "this there, and tell me what it shows."
                % (name, str(exc)[:300]),
                "error",
                "tool raised an exception",
                "Error: %s" % str(exc)[:200])
    record_audit(ctx.session, {
        "time": datetime.now().isoformat(timespec="seconds"),
        "user_order": ctx.user_order[:300],
        "source": getattr(ctx, "source", "chat"),
        "tool": outcome.get("tool_label") or name,
        "reason": reason,
        "inputs": outcome.get("input_summary", ""),
        "status": outcome.get("status", ""),
        "result": outcome.get("result_summary", ""),
    })
    return outcome

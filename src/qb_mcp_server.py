"""v73: the QuickBooks SANDBOX MCP server - MCP Stage 2.

A true MCP server: it speaks the Model Context
Protocol over stdio (newline-delimited JSON-RPC:
initialize -> notifications/initialized ->
tools/list -> tools/call), the way any MCP host
would talk to it. The app (src/mcp_client.py)
spawns it as a subprocess per tool call; Mira's
get_chart_of_accounts reaches QuickBooks ONLY
through this protocol round-trip.

READ-ONLY BY CONSTRUCTION: every tool that
exists here only reads - the chart of accounts,
company info, and (v77) the company's reports
and open items: trial balance, customer and
vendor balances, open invoices, open bills,
profit and loss, balance sheet, cash flow,
receivables and payables aging, recent
transactions, and one account's general-ledger
activity. There is no create, update, delete,
post, pay or send tool to call - the fence is
the tools/list itself, not a promise checked
later.

SANDBOX PINNED: QuickBooks data calls go to
SANDBOX_API_BASE and nowhere else. No production
data host string exists in this file. The token
refresh call goes to Intuit's shared OAuth
platform host (the same host serves sandbox and
production OAuth; the sandbox-ness comes from
the sandbox app keys + sandbox data host).
Loopback overrides (QB_API_BASE_URL /
QB_OAUTH_BASE_URL) are honoured ONLY for
http://127.0.0.1 / http://localhost - they are
the offline test battery's seam and can never
point this server at another real host.

Credentials arrive ONLY through the environment
the app passes when it spawns this process:
QB_CLIENT_ID, QB_CLIENT_SECRET, QB_ACCESS_TOKEN,
QB_REFRESH_TOKEN, QB_REALM_ID. Nothing is read
from disk, nothing is written to disk, and no
credential or token is ever printed - stdout is
the protocol channel and stderr stays clean of
secrets. When a refresh rotates the tokens, the
new pair rides back inside the tool result's
structuredContent ("qb_token_update") so the
app can update its session; the pair never
appears in the human-readable text.

Standard library only - no new dependency.
Run directly for a manual smoke test:
  python3 -m src.qb_mcp_server   (then type JSON-RPC lines)
"""

import base64
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import date, timedelta

SANDBOX_API_BASE = "https://sandbox-quickbooks.api.intuit.com"
OAUTH_BASE = "https://oauth.platform.intuit.com"
PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "quickbooks-sandbox",
               "version": "1.0.0"}

TOOL_DEFS = [
    {
        "name": "get_chart_of_accounts",
        "description": (
            "Read the chart of accounts of the "
            "connected QuickBooks SANDBOX company "
            "(account names, types, balances, active "
            "flags). Read-only - it changes nothing "
            "in QuickBooks."),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "get_company_info",
        "description": (
            "Read the connected QuickBooks SANDBOX "
            "company's basic info (name, country, "
            "fiscal year start). Read-only."),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "get_trial_balance",
        "description": (
            "Read the trial balance of the connected "
            "QuickBooks SANDBOX company (per-account "
            "debits and credits from QuickBooks' own "
            "TrialBalance report, with the totals and "
            "whether they tie). Read-only."),
        "inputSchema": {
            "type": "object",
            "properties": {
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
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_customer_balances",
        "description": (
            "Read what customers owe the connected "
            "QuickBooks SANDBOX company (the "
            "CustomerBalance report). An optional "
            "customer name answers for just that "
            "customer. Read-only."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "customer": {
                    "type": "string",
                    "description": ("Optional: only "
                                    "answer for the "
                                    "customer whose "
                                    "name contains "
                                    "this text."),
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_vendor_balances",
        "description": (
            "Read what the connected QuickBooks "
            "SANDBOX company owes its vendors (the "
            "VendorBalance report). An optional "
            "vendor name answers for just that "
            "vendor. Read-only."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "vendor": {
                    "type": "string",
                    "description": ("Optional: only "
                                    "answer for the "
                                    "vendor whose "
                                    "name contains "
                                    "this text."),
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_open_invoices",
        "description": (
            "List the connected QuickBooks SANDBOX "
            "company's open invoices (balance still "
            "owed): document number, customer, "
            "dates, total and balance. Read-only."),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "get_open_bills",
        "description": (
            "List the connected QuickBooks SANDBOX "
            "company's open bills (balance still "
            "owed): vendor, dates, total and "
            "balance. Read-only."),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "get_profit_and_loss",
        "description": (
            "Read the profit and loss of the "
            "connected QuickBooks SANDBOX company "
            "for a period (year to date by "
            "default): income, expenses and net "
            "income from QuickBooks' own report. "
            "Read-only."),
        "inputSchema": {
            "type": "object",
            "properties": {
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
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_balance_sheet",
        "description": (
            "Read the balance sheet of the connected "
            "QuickBooks SANDBOX company (assets, "
            "liabilities and equity, as of today by "
            "default) from QuickBooks' own report. "
            "Read-only."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "end_date": {
                    "type": "string",
                    "description": ("Optional as-of "
                                    "date, YYYY-MM-DD."),
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_cash_flow",
        "description": (
            "Read the cash flow statement of the "
            "connected QuickBooks SANDBOX company "
            "for a period (year to date by default) "
            "from QuickBooks' own CashFlow report. "
            "Read-only."),
        "inputSchema": {
            "type": "object",
            "properties": {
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
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_ar_aging",
        "description": (
            "Read the receivables aging of the "
            "connected QuickBooks SANDBOX company: "
            "per customer, how much is current and "
            "how much is 31-60, 61-90 and 91+ days "
            "old. Read-only."),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "get_ap_aging",
        "description": (
            "Read the payables aging of the "
            "connected QuickBooks SANDBOX company: "
            "per vendor, how much is current and "
            "how much is 31-60, 61-90 and 91+ days "
            "old. Read-only."),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "get_recent_transactions",
        "description": (
            "List the connected QuickBooks SANDBOX "
            "company's recent transactions (newest "
            "first, last 90 days by default), "
            "capped at the requested limit. "
            "Read-only."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "limit": {
                    "type": "integer",
                    "description": ("Optional: how "
                                    "many of the "
                                    "newest to show "
                                    "(default 25, "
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
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_account_activity",
        "description": (
            "Read one account's general-ledger "
            "activity in the connected QuickBooks "
            "SANDBOX company: every line posted to "
            "the named account in the period (year "
            "to date by default), with dates, "
            "types, names, amounts and the running "
            "balance where the report gives one. "
            "Read-only."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "account": {
                    "type": "string",
                    "description": ("The account "
                                    "name (or part "
                                    "of it) to read "
                                    "activity for."),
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
            },
            "required": ["account"],
            "additionalProperties": False,
        },
    },
]

TOOL_NAMES = [t["name"] for t in TOOL_DEFS]


# ------------------------------------------------------------------
# Environment / endpoints
# ------------------------------------------------------------------

def _loopback_only(override, default):
    if override and (override.startswith("http://127.0.0.1")
                     or override.startswith("http://localhost")):
        return override.rstrip("/")
    return default


def api_base():
    return _loopback_only(os.environ.get("QB_API_BASE_URL"),
                          SANDBOX_API_BASE)


def oauth_base():
    return _loopback_only(os.environ.get("QB_OAUTH_BASE_URL"),
                          OAUTH_BASE)


def _env(name):
    value = os.environ.get(name, "")
    return value.strip() if isinstance(value, str) else ""


# ------------------------------------------------------------------
# QuickBooks HTTP (urllib; the loopback seam is how tests mock it)
# ------------------------------------------------------------------

class QBError(Exception):
    pass


def _http_get(url, access_token):
    req = urllib.request.Request(
        url,
        headers={"Authorization": "Bearer " + access_token,
                 "Accept": "application/json"},
        method="GET")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(
                resp.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            parsed = json.loads(body or "{}")
        except Exception:
            parsed = {}
        return exc.code, parsed


def _refresh_tokens():
    """Exchange the refresh token for a fresh pair.
    Returns the pair dict, or None when the refresh
    cannot be done (missing keys / Intuit refused)."""
    client_id = _env("QB_CLIENT_ID")
    client_secret = _env("QB_CLIENT_SECRET")
    refresh = _env("QB_REFRESH_TOKEN")
    if not (client_id and client_secret and refresh):
        return None
    basic = base64.b64encode(
        ("%s:%s" % (client_id, client_secret))
        .encode("utf-8")).decode("ascii")
    data = urllib.parse.urlencode({
        "grant_type": "refresh_token",
        "refresh_token": refresh,
    }).encode("utf-8")
    req = urllib.request.Request(
        oauth_base() + "/oauth2/v1/tokens/bearer",
        data=data,
        headers={"Authorization": "Basic " + basic,
                 "Content-Type":
                     "application/x-www-form-urlencoded",
                 "Accept": "application/json"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(
                resp.read().decode("utf-8", "replace") or "{}")
    except Exception:
        return None
    if not payload.get("access_token"):
        return None
    return {
        "access_token": payload.get("access_token"),
        "refresh_token": payload.get("refresh_token") or refresh,
        "expires_in": payload.get("expires_in"),
        "refresh_expires_in":
            payload.get("x_refresh_token_expires_in"),
    }


def _qb_get(path):
    """GET a sandbox company endpoint with the
    session's access token; on a 401, refresh once
    and retry. Returns (payload, token_update) -
    token_update is the rotated pair when a refresh
    happened, else None. Raises QBError with a
    secret-free message on failure."""
    realm = _env("QB_REALM_ID")
    token = _env("QB_ACCESS_TOKEN")
    if not realm or not token:
        raise QBError(
            "QuickBooks sandbox is not connected: this "
            "server was given no access token or no "
            "company realm id, so there is no company "
            "to read. Connect QuickBooks (sandbox) on "
            "the Settings page first.")
    url = "%s/v3/company/%s/%s" % (api_base(), realm, path)
    status, payload = _http_get(url, token)
    update = None
    if status == 401:
        pair = _refresh_tokens()
        if pair is None:
            raise QBError(
                "QuickBooks sandbox refused the access "
                "token (401) and the refresh token did "
                "not produce a new one. Reconnect "
                "QuickBooks (sandbox) on the Settings "
                "page.")
        update = pair
        status, payload = _http_get(url, pair["access_token"])
    if status != 200:
        fault = ""
        try:
            fault = (payload.get("Fault", {})
                     .get("Error", [{}])[0]
                     .get("Message", ""))
        except Exception:
            fault = ""
        raise QBError(
            "QuickBooks sandbox answered HTTP %s%s."
            % (status, (": " + fault) if fault else ""))
    return payload, update


def _money(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return ""
    sign = "-" if number < 0 else ""
    return "%s$%s" % (sign, format(abs(number), ",.2f"))


# ------------------------------------------------------------------
# The tools
# ------------------------------------------------------------------

def _tool_chart(_args):
    query = urllib.parse.urlencode({
        "query": ("SELECT * FROM Account "
                  "STARTPOSITION 1 MAXRESULTS 1000"),
        "minorversion": "65",
    })
    payload, update = _qb_get("query?%s" % query)
    accounts = (payload.get("QueryResponse", {})
                .get("Account", []) or [])
    rows = []
    for acct in accounts:
        if not isinstance(acct, dict):
            continue
        rows.append({
            "id": str(acct.get("Id", "")),
            "name": str(acct.get("FullyQualifiedName")
                        or acct.get("Name") or ""),
            "type": str(acct.get("AccountType", "")),
            "subtype": str(acct.get("AccountSubType", "")),
            "balance": acct.get("CurrentBalance"),
            "active": bool(acct.get("Active", True)),
        })
    realm = _env("QB_REALM_ID")
    lines = [
        "Chart of accounts - QuickBooks SANDBOX company "
        "(realm %s), read live through the QuickBooks "
        "MCP server (sandbox)." % realm,
        "%d account(s) came back." % len(rows),
        "",
    ]
    for row in rows:
        bal = _money(row["balance"])
        lines.append("- %s (%s%s)%s%s" % (
            row["name"] or "(unnamed)",
            row["type"],
            (" / " + row["subtype"]) if row["subtype"] else "",
            (" - balance " + bal) if bal else "",
            "" if row["active"] else " - INACTIVE"))
    lines.append("")
    lines.append(
        "Read-only: nothing was posted, changed or "
        "sent in QuickBooks. This is Intuit's sandbox "
        "test company, never a real company's books.")
    structured = {"accounts": rows, "realm_id": realm,
                  "sandbox": True}
    if update is not None:
        structured["qb_token_update"] = update
    return "\n".join(lines), structured


def _tool_company(_args):
    realm = _env("QB_REALM_ID")
    payload, update = _qb_get("companyinfo/%s" % realm)
    info = payload.get("CompanyInfo", {}) or {}
    name = str(info.get("CompanyName")
               or info.get("LegalName") or "(unnamed)")
    lines = [
        "Company info - QuickBooks SANDBOX, read "
        "through the QuickBooks MCP server (sandbox).",
        "Company: %s" % name,
        "Country: %s" % (info.get("Country") or ""),
        "Fiscal year starts: %s"
        % (info.get("FiscalYearStartMonth") or ""),
        "Realm: %s" % realm,
        "Read-only: nothing was changed in QuickBooks.",
    ]
    structured = {"company_name": name, "realm_id": realm,
                  "sandbox": True}
    if update is not None:
        structured["qb_token_update"] = update
    return "\n".join(lines), structured


# ------------------------------------------------------------------
# v77: the report + open-item reads ("Mira reads
# everything from QuickBooks"). One shared flattener
# walks Intuit's report JSON (Header / Columns /
# Rows of sections, data rows and Summary rows) so
# every report tool renders from the same parsed
# shape instead of nine ad-hoc parsers.
# ------------------------------------------------------------------

def _head(title):
    return ("%s - QuickBooks SANDBOX company "
            "(realm %s), read live through the "
            "QuickBooks MCP server (sandbox)."
            % (title, _env("QB_REALM_ID")))


_TAIL = ("Read-only: nothing was posted, changed or "
         "sent in QuickBooks. This is Intuit's sandbox "
         "test company, never a real company's books.")

# The attribution every v77 audit summary carries,
# the way the chart's summary names the server.
_VIA = "via QuickBooks MCP server (sandbox)"


def _done(lines, structured, update):
    lines.append("")
    lines.append(_TAIL)
    structured.setdefault("realm_id", _env("QB_REALM_ID"))
    structured.setdefault("sandbox", True)
    if update is not None:
        structured["qb_token_update"] = update
    return "\n".join(lines), structured


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _report(name, params=None):
    query = {"minorversion": "65"}
    for key, val in (params or {}).items():
        if val:
            query[key] = val
    return _qb_get("reports/%s?%s"
                   % (name, urllib.parse.urlencode(query)))


def _query(sql):
    qs = urllib.parse.urlencode(
        {"query": sql, "minorversion": "65"})
    return _qb_get("query?%s" % qs)


def _period(args, default_start=None):
    """(start, end) YYYY-MM-DD strings: the caller's
    dates when given, else Jan 1 of this year (or
    default_start) through today."""
    today = date.today()
    start = str((args or {}).get("start_date") or "").strip()
    end = str((args or {}).get("end_date") or "").strip()
    if not start:
        start = default_start or "%04d-01-01" % today.year
    if not end:
        end = today.isoformat()
    return start, end


def _cell_str(cell):
    if isinstance(cell, dict):
        return str(cell.get("value") or "")
    return ""


def _flatten_rows(rows, depth=0, out=None):
    """Walk a report's Rows into a flat list of
    {depth, type, label, id, values} entries, in
    document order. type is 'section' (a Header),
    'summary' (a Summary row) or the row's own type
    ('Data' for ordinary lines). Malformed rows are
    skipped, never fatal."""
    if out is None:
        out = []
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        header = row.get("Header")
        if isinstance(header, dict):
            cells = header.get("ColData") or []
            out.append({
                "depth": depth, "type": "section",
                "label": _cell_str(cells[0]) if cells else "",
                "id": (cells[0].get("id")
                       if cells and isinstance(cells[0], dict)
                       else None),
                "values": [_cell_str(c) for c in cells[1:]],
            })
            _flatten_rows((row.get("Rows") or {}).get("Row"),
                          depth + 1, out)
            summary = row.get("Summary")
            if isinstance(summary, dict):
                cells = summary.get("ColData") or []
                out.append({
                    "depth": depth, "type": "summary",
                    "label": _cell_str(cells[0]) if cells else "",
                    "id": None,
                    "values": [_cell_str(c)
                               for c in cells[1:]],
                })
            continue
        summary = row.get("Summary")
        if isinstance(summary, dict) \
                and not isinstance(row.get("ColData"), list):
            cells = summary.get("ColData") or []
            out.append({
                "depth": depth, "type": "summary",
                "label": _cell_str(cells[0]) if cells else "",
                "id": None,
                "values": [_cell_str(c) for c in cells[1:]],
            })
            continue
        cells = row.get("ColData")
        if isinstance(cells, list) and cells:
            out.append({
                "depth": depth,
                "type": str(row.get("type") or "Data"),
                "label": _cell_str(cells[0]),
                "id": (cells[0].get("id")
                       if isinstance(cells[0], dict) else None),
                "values": [_cell_str(c) for c in cells[1:]],
            })
            _flatten_rows((row.get("Rows") or {}).get("Row"),
                          depth + 1, out)
    return out


def _flat_report(payload):
    rows = ((payload.get("Rows") or {}).get("Row")) or []
    return _flatten_rows(rows)


def _report_titles(payload):
    cols = ((payload.get("Columns") or {})
            .get("Column")) or []
    return [str(c.get("ColTitle") or "")
            if isinstance(c, dict) else "" for c in cols]


def _report_period(payload):
    hdr = payload.get("Header") or {}
    if not isinstance(hdr, dict):
        return "", ""
    return (str(hdr.get("StartPeriod") or ""),
            str(hdr.get("EndPeriod") or ""))


def _find(flat, *needles):
    """The first flattened entry whose label equals
    any needle (case-insensitive), else None."""
    wanted = [n.lower() for n in needles]
    for entry in flat:
        if entry["label"].strip().lower() in wanted:
            return entry
    return None


def _amount_of(entry):
    """The first numeric value of a flattened entry
    (report amount columns sit right of the label)."""
    for raw in (entry or {}).get("values") or []:
        num = _num(raw)
        if num is not None:
            return num
    return None


def _render_statement(flat):
    """Render a one-amount-column statement (P&L,
    balance sheet, cash flow) as indented lines."""
    lines = []
    for entry in flat:
        indent = "  " * entry["depth"]
        amount = _amount_of(entry)
        amt = _money(amount) if amount is not None else ""
        if entry["type"] == "section":
            lines.append("%s%s" % (indent, entry["label"]))
        elif entry["type"] == "summary":
            lines.append("%s- %s%s" % (
                indent, entry["label"],
                (": " + amt) if amt else ""))
        else:
            lines.append("%s- %s%s" % (
                indent, entry["label"],
                (": " + amt) if amt else ""))
    return lines


def _tool_trial_balance(args):
    params = {}
    if str(args.get("start_date") or "").strip():
        params["start_date"] = str(args["start_date"]).strip()
    if str(args.get("end_date") or "").strip():
        params["end_date"] = str(args["end_date"]).strip()
    payload, update = _report("TrialBalance", params)
    flat = _flat_report(payload)
    rows = []
    total_debit = 0.0
    total_credit = 0.0
    for entry in flat:
        if entry["type"] == "summary":
            continue
        if entry["type"] == "section":
            continue
        vals = entry["values"]
        debit = _num(vals[0]) if len(vals) > 0 else None
        credit = _num(vals[1]) if len(vals) > 1 else None
        if debit is None and credit is None:
            continue
        rows.append({"account": entry["label"],
                     "debit": debit, "credit": credit})
        total_debit += debit or 0.0
        total_credit += credit or 0.0
    difference = round(total_debit - total_credit, 2)
    start, end = _report_period(payload)
    lines = [_head("Trial balance")]
    if start or end:
        lines.append("Period: %s to %s (the report's own "
                     "header)." % (start, end))
    lines.append("")
    if not rows:
        lines.append("The trial balance came back with no "
                     "account rows for this period - there "
                     "is nothing to tie out.")
        return _done(lines, {
            "rows": [], "total_debit": 0.0,
            "total_credit": 0.0, "difference": 0.0,
            "summary": "Trial balance read " + _VIA
                       + ": no account rows for this "
                         "period."}, update)
    for row in rows:
        parts = []
        if row["debit"]:
            parts.append("debit " + _money(row["debit"]))
        if row["credit"]:
            parts.append("credit " + _money(row["credit"]))
        lines.append("- %s - %s"
                     % (row["account"] or "(unnamed)",
                        ", ".join(parts) or "no balance"))
    lines.append("")
    if difference == 0:
        lines.append(
            "TOTALS: debits %s, credits %s - difference "
            "$0.00. The trial balance TIES."
            % (_money(total_debit), _money(total_credit)))
        verdict = "ties at $0.00 difference"
    else:
        lines.append(
            "TOTALS: debits %s, credits %s - OUT OF "
            "BALANCE by %s. A trial balance must tie; "
            "treat this as a red flag in the data, not "
            "a rounding note."
            % (_money(total_debit), _money(total_credit),
               _money(abs(difference))))
        verdict = ("OUT OF BALANCE by %s"
                   % _money(abs(difference)))
    return _done(lines, {
        "rows": rows, "total_debit": round(total_debit, 2),
        "total_credit": round(total_credit, 2),
        "difference": difference,
        "summary": "Trial balance read " + _VIA
                   + ": %d accounts, debits %s, credits "
                     "%s - %s."
                   % (len(rows), _money(total_debit),
                      _money(total_credit), verdict)}, update)


def _balances(report_name, title, noun, key, args, arg_name):
    prefix = "%s read %s: " % (title, _VIA)
    """Shared customer/vendor balance read: a flat
    name + amount report, with an optional
    case-insensitive name filter. A filter miss
    answers honestly and names who DOES have a
    balance - it never invents one."""
    payload, update = _report(report_name)
    flat = _flat_report(payload)
    rows = []
    for entry in flat:
        if entry["type"] != "Data":
            continue
        amount = _amount_of(entry)
        if amount is None:
            continue
        rows.append({"name": entry["label"],
                     "balance": amount})
    total = round(sum(r["balance"] for r in rows), 2)
    wanted = str(args.get(arg_name) or "").strip()
    lines = [_head(title), ""]
    if not rows:
        lines.append("No %s has a balance in the sandbox "
                     "books right now - the report came "
                     "back empty." % noun)
        return _done(lines, {
            key: [], "total": 0.0, "filter": wanted or None,
            "summary": prefix + "no %s has a balance."
                       % noun}, update)
    if wanted:
        hits = [r for r in rows
                if wanted.lower() in r["name"].lower()]
        if not hits:
            names = ", ".join(r["name"] for r in rows)
            lines.append(
                "No %s matching '%s' has a balance in "
                "the sandbox books. The %ss with "
                "balances are: %s."
                % (noun, wanted, noun, names))
            return _done(lines, {
                key: rows, "total": total, "filter": wanted,
                "summary": prefix + "no %s matching '%s' "
                           "has a balance."
                           % (noun, wanted)}, update)
        for row in hits:
            lines.append("- %s: %s"
                         % (row["name"], _money(row["balance"])))
        hit_total = round(sum(r["balance"] for r in hits), 2)
        lines.append("")
        lines.append("That is the balance for the %s "
                     "matching '%s'." % (noun, wanted))
        return _done(lines, {
            key: hits, "total": hit_total, "filter": wanted,
            "summary": prefix + "%s matching '%s' - %s."
                       % (noun, wanted,
                          _money(hit_total))}, update)
    for row in rows:
        lines.append("- %s: %s"
                     % (row["name"], _money(row["balance"])))
    lines.append("")
    lines.append("Total: %s across %d %s(s)."
                 % (_money(total), len(rows), noun))
    return _done(lines, {
        key: rows, "total": total, "filter": None,
        "summary": prefix + "%d %s(s), total %s."
                   % (len(rows), noun,
                      _money(total))}, update)


def _tool_customer_balances(args):
    return _balances("CustomerBalance", "Customer balances",
                     "customer", "customers", args, "customer")


def _tool_vendor_balances(args):
    return _balances("VendorBalance", "Vendor balances",
                     "vendor", "vendors", args, "vendor")


def _open_items(entity, title, noun, ref_key):
    prefix = "%s read %s: " % (title, _VIA)
    """Shared open-invoice / open-bill read: a query
    for Balance > 0, rendered as a workpaper list."""
    sql = ("SELECT * FROM %s WHERE Balance > '0' "
           "STARTPOSITION 1 MAXRESULTS 1000" % entity)
    payload, update = _query(sql)
    items = ((payload.get("QueryResponse") or {})
             .get(entity)) or []
    rows = []
    total_balance = 0.0
    for item in items:
        if not isinstance(item, dict):
            continue
        ref = item.get(ref_key) or {}
        balance = _num(item.get("Balance")) or 0.0
        total_balance += balance
        rows.append({
            "doc_number": str(item.get("DocNumber") or ""),
            "name": str(ref.get("name") or ""),
            "txn_date": str(item.get("TxnDate") or ""),
            "due_date": str(item.get("DueDate") or ""),
            "total": _num(item.get("TotalAmt")),
            "balance": balance,
        })
    lines = [_head(title), ""]
    if not rows:
        lines.append("No open %ss - every %s in the "
                     "sandbox books is settled."
                     % (noun, noun))
        return _done(lines, {
            "items": [], "count": 0, "total_balance": 0.0,
            "summary": prefix + "none open."},
            update)
    for row in rows:
        doc = ("#%s " % row["doc_number"]
               if row["doc_number"] else "")
        lines.append(
            "- %s%s - dated %s, due %s - total %s, "
            "still owed %s"
            % (doc, row["name"] or "(unnamed)",
               row["txn_date"] or "?", row["due_date"] or "?",
               _money(row["total"]) or "?",
               _money(row["balance"])))
    lines.append("")
    lines.append("%d open %s(s); total still owed %s."
                 % (len(rows), noun,
                    _money(round(total_balance, 2))))
    return _done(lines, {
        "items": rows, "count": len(rows),
        "total_balance": round(total_balance, 2),
        "summary": prefix + "%d open, %s still owed."
                   % (len(rows),
                      _money(round(total_balance, 2)))},
        update)


def _tool_open_invoices(args):
    return _open_items("Invoice", "Open invoices",
                       "invoice", "CustomerRef")


def _tool_open_bills(args):
    return _open_items("Bill", "Open bills",
                       "bill", "VendorRef")


def _statement(report_name, title, args, period=True):
    """Shared one-amount-column statement read (P&L,
    cash flow): the flattened report, rendered, with
    the key totals lifted out by label."""
    if period:
        start, end = _period(args)
        params = {"start_date": start, "end_date": end}
    else:
        params = {}
        end = str(args.get("end_date") or "").strip() \
            or date.today().isoformat()
        params["end_date"] = end
        start = ""
    payload, update = _report(report_name, params)
    flat = _flat_report(payload)
    rstart, rend = _report_period(payload)
    lines = [_head(title)]
    if period:
        lines.append("Period: %s to %s."
                     % (rstart or start, rend or end))
    else:
        lines.append("As of: %s." % (rend or end))
    lines.append("")
    body = _render_statement(flat)
    if not body:
        lines.append("The report came back empty for "
                     "this period - no lines to show.")
    lines.extend(body)
    return payload, flat, lines, update, (rstart or start,
                                          rend or end)


def _tool_profit_and_loss(args):
    _payload, flat, lines, update, (start, end) = \
        _statement("ProfitAndLoss", "Profit and loss", args)
    income = _amount_of(_find(flat, "Total Income"))
    expenses = _amount_of(_find(flat, "Total Expenses",
                                      "Total Expenditures"))
    net = _amount_of(_find(flat, "Net Income",
                                 "Net Income (Loss)",
                                 "Net Earnings"))
    bits = []
    if income is not None:
        bits.append("income %s" % _money(income))
    if expenses is not None:
        bits.append("expenses %s" % _money(expenses))
    if net is not None:
        bits.append("net income %s" % _money(net))
    summary = ("Profit and loss " + _VIA + ": %s to %s - %s."
               % (start, end, ", ".join(bits))
               if bits else
               "Profit and loss read " + _VIA + " for %s to %s."
               % (start, end))
    return _done(lines, {
        "total_income": income, "total_expenses": expenses,
        "net_income": net, "start_date": start,
        "end_date": end, "summary": summary}, update)


def _tool_balance_sheet(args):
    _payload, flat, lines, update, (_s, end) = _statement(
        "BalanceSheet", "Balance sheet", args, period=False)
    assets = _amount_of(_find(flat, "Total Assets"))
    liab = _amount_of(_find(flat, "Total Liabilities"))
    equity = _amount_of(_find(flat, "Total Equity",
                                "Total Stockholder's Equity",
                                "Total Shareholder's Equity"))
    le_total = _amount_of(_find(
        flat, "Total Liabilities and Equity",
        "Total Liabilities & Equity"))
    if assets is not None and le_total is not None:
        diff = round(assets - le_total, 2)
        lines.append("")
        if diff == 0:
            lines.append("Check: assets %s = liabilities "
                         "and equity %s - the balance "
                         "sheet BALANCES."
                         % (_money(assets), _money(le_total)))
        else:
            lines.append("Check: assets %s vs liabilities "
                         "and equity %s - DIFFERENT by %s. "
                         "A balance sheet must balance; "
                         "treat this as a red flag in the "
                         "data."
                         % (_money(assets), _money(le_total),
                            _money(abs(diff))))
    bits = []
    if assets is not None:
        bits.append("assets %s" % _money(assets))
    if liab is not None:
        bits.append("liabilities %s" % _money(liab))
    if equity is not None:
        bits.append("equity %s" % _money(equity))
    summary = ("Balance sheet " + _VIA + ": as of %s - %s."
               % (end, ", ".join(bits)) if bits else
               "Balance sheet read " + _VIA + " as of %s." % end)
    return _done(lines, {
        "total_assets": assets, "total_liabilities": liab,
        "total_equity": equity, "as_of": end,
        "summary": summary}, update)


def _tool_cash_flow(args):
    _payload, flat, lines, update, (start, end) = \
        _statement("CashFlow", "Cash flow statement", args)
    net = _amount_of(_find(flat, "Net cash flow",
                                 "Net cash increase for period",
                                 "Net cash decrease for period"))
    end_cash = _amount_of(_find(
        flat, "Cash at end of period",
        "Ending cash balance", "Cash, end of period"))
    bits = []
    if net is not None:
        bits.append("net cash change %s" % _money(net))
    if end_cash is not None:
        bits.append("ending cash %s" % _money(end_cash))
    summary = ("Cash flow " + _VIA + ": %s to %s - %s."
               % (start, end, ", ".join(bits)) if bits
               else "Cash flow read " + _VIA + " for %s to %s."
               % (start, end))
    return _done(lines, {
        "net_cash_change": net, "ending_cash": end_cash,
        "start_date": start, "end_date": end,
        "summary": summary}, update)


def _aging(report_name, title, noun, key):
    prefix = "%s read %s: " % (title, _VIA)
    """Shared AR/AP aging read: buckets come from the
    report's OWN column titles, so the buckets shown
    are the buckets QuickBooks used."""
    payload, update = _report(report_name)
    flat = _flat_report(payload)
    titles = _report_titles(payload)
    bucket_titles = [t for t in titles[1:-1] if t] \
        if len(titles) > 2 else []
    rows = []
    totals = {}
    for entry in flat:
        vals = entry["values"]
        if entry["type"] == "Data":
            buckets = {}
            for i, raw in enumerate(vals[:-1]):
                label = (bucket_titles[i]
                         if i < len(bucket_titles)
                         else "bucket %d" % (i + 1))
                num = _num(raw)
                if num is not None:
                    buckets[label] = num
            rows.append({"name": entry["label"],
                         "buckets": buckets,
                         "total": _num(vals[-1])
                         if vals else None})
        elif entry["type"] == "summary":
            for i, raw in enumerate(vals[:-1]):
                label = (bucket_titles[i]
                         if i < len(bucket_titles)
                         else "bucket %d" % (i + 1))
                num = _num(raw)
                if num is not None:
                    totals[label] = num
            if vals:
                grand = _num(vals[-1])
                if grand is not None:
                    totals["Total"] = grand
    if not totals and rows:
        for row in rows:
            for label, num in row["buckets"].items():
                totals[label] = round(
                    totals.get(label, 0.0) + num, 2)
            if row["total"] is not None:
                totals["Total"] = round(
                    totals.get("Total", 0.0) + row["total"], 2)
    lines = [_head(title), ""]
    if not rows:
        lines.append("The aging is empty - no %s has an "
                     "open balance in the sandbox books."
                     % noun)
        return _done(lines, {
            key: [], "totals": {},
            "summary": prefix + "empty."}, update)
    for row in rows:
        parts = ["%s %s" % (label, _money(num))
                 for label, num in row["buckets"].items()
                 if num]
        lines.append("- %s - %s - total %s"
                     % (row["name"] or "(unnamed)",
                        "; ".join(parts) or "no open amount",
                        _money(row["total"]) or "?"))
    lines.append("")
    total_bits = ["%s %s" % (label, _money(num))
                  for label, num in totals.items() if num]
    lines.append("Totals: %s."
                 % ("; ".join(total_bits) or "none"))
    grand = totals.get("Total")
    summary = (prefix + "%d %s(s), total %s."
               % (len(rows), noun,
                  _money(grand) if grand is not None
                  else "unknown"))
    return _done(lines, {key: rows, "totals": totals,
                         "summary": summary}, update)


def _tool_ar_aging(_args):
    return _aging("AgedReceivables", "Receivables aging",
                  "customer", "customers")


def _tool_ap_aging(_args):
    return _aging("AgedPayables", "Payables aging",
                  "vendor", "vendors")


def _col_index(titles, *needles):
    for i, title in enumerate(titles):
        low = title.strip().lower()
        for needle in needles:
            if needle in low:
                return i
    return None


def _tool_recent_transactions(args):
    today = date.today()
    default_start = (today - timedelta(days=90)).isoformat()
    start, end = _period(args, default_start=default_start)
    try:
        limit = int(args.get("limit") or 25)
    except (TypeError, ValueError):
        limit = 25
    limit = max(1, min(limit, 100))
    payload, update = _report(
        "TransactionList",
        {"start_date": start, "end_date": end})
    flat = _flat_report(payload)
    titles = _report_titles(payload)
    i_date = _col_index(titles, "date")
    i_type = _col_index(titles, "transaction type", "type")
    i_num = _col_index(titles, "num")
    i_name = _col_index(titles, "name")
    i_memo = _col_index(titles, "memo")
    i_amt = _col_index(titles, "amount")

    def cell(entry, idx):
        if idx is None:
            return ""
        if idx == 0:
            return entry["label"]
        vals = entry["values"]
        return vals[idx - 1] if idx - 1 < len(vals) else ""

    rows = []
    for entry in flat:
        if entry["type"] != "Data":
            continue
        rows.append({
            "date": cell(entry, i_date),
            "type": cell(entry, i_type),
            "doc_number": cell(entry, i_num),
            "name": cell(entry, i_name),
            "memo": cell(entry, i_memo),
            "amount": _num(cell(entry, i_amt)),
        })
    rows.reverse()  # the report runs oldest first
    shown = rows[:limit]
    lines = [_head("Recent transactions")]
    lines.append("Period: %s to %s." % (start, end))
    lines.append("")
    if not rows:
        lines.append("No transactions in this period in "
                     "the sandbox books.")
        return _done(lines, {
            "transactions": [], "shown": 0, "total_rows": 0,
            "summary": "Recent transactions read " + _VIA + ": none in "
                       "%s to %s." % (start, end)}, update)
    for row in shown:
        bits = [row["date"] or "?"]
        if row["type"]:
            bits.append(row["type"])
        if row["doc_number"]:
            bits.append("#" + row["doc_number"])
        if row["name"]:
            bits.append(row["name"])
        if row["memo"]:
            bits.append("- " + row["memo"])
        if row["amount"] is not None:
            bits.append("- " + _money(row["amount"]))
        lines.append("- " + " ".join(bits))
    lines.append("")
    if len(rows) > len(shown):
        lines.append("Showing the newest %d of %d "
                     "transactions (cap %d - ask for a "
                     "smaller period to see the rest)."
                     % (len(shown), len(rows), limit))
    else:
        lines.append("Showing all %d transactions in "
                     "this period." % len(rows))
    return _done(lines, {
        "transactions": shown, "shown": len(shown),
        "total_rows": len(rows),
        "summary": "Recent transactions read " + _VIA + ": newest %d "
                   "of %d, %s to %s."
                   % (len(shown), len(rows), start, end)},
        update)


def _tool_account_activity(args):
    account = str(args.get("account") or "").strip()
    if not account:
        raise QBError(
            "get_account_activity needs the account name "
            "- tell me which account to read (for "
            "example 'Rent' or 'Checking') and I will "
            "pull its activity.")
    start, end = _period(args)
    payload, update = _report(
        "GeneralLedger",
        {"start_date": start, "end_date": end})
    flat = _flat_report(payload)
    titles = _report_titles(payload)
    i_type = _col_index(titles, "transaction type", "type")
    i_num = _col_index(titles, "num")
    i_name = _col_index(titles, "name")
    i_memo = _col_index(titles, "memo")
    i_amt = _col_index(titles, "amount")
    i_debit = _col_index(titles, "debit")
    i_credit = _col_index(titles, "credit")
    i_bal = _col_index(titles, "balance")

    def cell(entry, idx):
        if idx is None:
            return ""
        if idx == 0:
            return entry["label"]
        vals = entry["values"]
        return vals[idx - 1] if idx - 1 < len(vals) else ""

    # Group the flat walk back into account sections.
    sections = []
    current = None
    for entry in flat:
        if entry["type"] == "section" \
                and entry["depth"] == 0:
            current = {"name": entry["label"], "rows": [],
                       "summary": None}
            sections.append(current)
        elif current is not None:
            if entry["type"] == "summary" \
                    and entry["depth"] == 0:
                current["summary"] = entry
            elif entry["type"] == "Data":
                current["rows"].append(entry)
    names = [s["name"] for s in sections]
    wanted = account.lower()
    match = None
    for section in sections:
        if section["name"].strip().lower() == wanted:
            match = section
            break
    if match is None:
        cands = [s for s in sections
                 if wanted in s["name"].lower()
                 or s["name"].lower() in wanted]
        if len(cands) == 1:
            match = cands[0]
        elif len(cands) > 1:
            lines = [_head("Account activity"), ""]
            lines.append(
                "'%s' matches more than one account: %s. "
                "Ask for one of those by its full name."
                % (account,
                   ", ".join(s["name"] for s in cands)))
            return _done(lines, {
                "account": None, "lines": [],
                "summary": "Account activity " + _VIA + ": '%s' is "
                           "ambiguous (%d matches)."
                           % (account, len(cands))}, update)
    lines = [_head("Account activity")]
    lines.append("Period: %s to %s." % (start, end))
    lines.append("")
    if match is None:
        lines.append(
            "No account matching '%s' appears in the "
            "general ledger for this period. Accounts "
            "with activity: %s."
            % (account, ", ".join(names) or "none"))
        return _done(lines, {
            "account": None, "lines": [],
            "summary": "Account activity " + _VIA + ": no account "
                       "matching '%s' in this period."
                       % account}, update)
    lines.append("Account: %s" % match["name"])
    out_rows = []
    for entry in match["rows"]:
        amount = _num(cell(entry, i_amt))
        if amount is None:
            debit = _num(cell(entry, i_debit))
            credit = _num(cell(entry, i_credit))
            if debit is not None or credit is not None:
                amount = (debit or 0.0) - (credit or 0.0)
        balance = _num(cell(entry, i_bal))
        out_rows.append({
            "date": cell(entry, 0),
            "type": cell(entry, i_type),
            "doc_number": cell(entry, i_num),
            "name": cell(entry, i_name),
            "memo": cell(entry, i_memo),
            "amount": amount, "balance": balance,
        })
        bits = [cell(entry, 0) or "?"]
        if cell(entry, i_type):
            bits.append(cell(entry, i_type))
        if cell(entry, i_num):
            bits.append("#" + cell(entry, i_num))
        if cell(entry, i_name):
            bits.append(cell(entry, i_name))
        if cell(entry, i_memo):
            bits.append("- " + cell(entry, i_memo))
        if amount is not None:
            bits.append("- " + _money(amount))
        if balance is not None:
            bits.append("- balance " + _money(balance))
        lines.append("- " + " ".join(bits))
    if not out_rows:
        lines.append("No lines posted to this account in "
                     "this period.")
    if match["summary"] is not None:
        total = _amount_of(match["summary"])
        if total is not None:
            lines.append("")
            lines.append("Account total for the period: %s"
                         % _money(total))
    return _done(lines, {
        "account": match["name"], "lines": out_rows,
        "summary": "Account activity read " + _VIA + ": %s, %d "
                   "line(s), %s to %s."
                   % (match["name"], len(out_rows),
                      start, end)}, update)


_TOOLS = {
    "get_chart_of_accounts": _tool_chart,
    "get_company_info": _tool_company,
    "get_trial_balance": _tool_trial_balance,
    "get_customer_balances": _tool_customer_balances,
    "get_vendor_balances": _tool_vendor_balances,
    "get_open_invoices": _tool_open_invoices,
    "get_open_bills": _tool_open_bills,
    "get_profit_and_loss": _tool_profit_and_loss,
    "get_balance_sheet": _tool_balance_sheet,
    "get_cash_flow": _tool_cash_flow,
    "get_ar_aging": _tool_ar_aging,
    "get_ap_aging": _tool_ap_aging,
    "get_recent_transactions": _tool_recent_transactions,
    "get_account_activity": _tool_account_activity,
}


# ------------------------------------------------------------------
# The MCP protocol (JSON-RPC over stdio)
# ------------------------------------------------------------------

def _result(req_id, result):
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _error(req_id, code, message):
    return {"jsonrpc": "2.0", "id": req_id,
            "error": {"code": code, "message": message}}


def handle(request):
    """One parsed JSON-RPC request -> the response
    dict, or None for notifications."""
    if not isinstance(request, dict):
        return _error(None, -32600, "Invalid request.")
    method = request.get("method", "")
    req_id = request.get("id")
    if req_id is None:
        return None  # a notification: never answered
    params = request.get("params") or {}
    if method == "initialize":
        return _result(req_id, {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": SERVER_INFO,
        })
    if method == "ping":
        return _result(req_id, {})
    if method == "tools/list":
        return _result(req_id, {"tools": TOOL_DEFS})
    if method == "tools/call":
        name = params.get("name", "")
        fn = _TOOLS.get(name)
        if fn is None:
            return _error(
                req_id, -32602,
                "Unknown tool '%s'. This server is "
                "read-only: its only tools are %s. "
                "There is no tool here that creates, "
                "updates, deletes or posts anything."
                % (name, ", ".join(TOOL_NAMES)))
        try:
            text, structured = fn(params.get("arguments")
                                  or {})
        except QBError as exc:
            return _result(req_id, {
                "content": [{"type": "text",
                             "text": str(exc)}],
                "isError": True,
            })
        except Exception as exc:  # never crash the server
            return _result(req_id, {
                "content": [{"type": "text",
                             "text": ("The QuickBooks "
                                      "sandbox read "
                                      "failed: %s"
                                      % str(exc)[:300])}],
                "isError": True,
            })
        return _result(req_id, {
            "content": [{"type": "text", "text": text}],
            "structuredContent": structured,
            "isError": False,
        })
    return _error(req_id, -32601,
                  "Method not found: %s" % method)


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except Exception:
            continue
        response = handle(request)
        if response is not None:
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()

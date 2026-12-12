"""v73: the QuickBooks SANDBOX MCP server - MCP Stage 2.

A true MCP server: it speaks the Model Context
Protocol over stdio (newline-delimited JSON-RPC:
initialize -> notifications/initialized ->
tools/list -> tools/call), the way any MCP host
would talk to it. The app (src/mcp_client.py)
spawns it as a subprocess per tool call; Mira's
get_chart_of_accounts reaches QuickBooks ONLY
through this protocol round-trip.

READ-ONLY BY CONSTRUCTION: the only tools that
exist here are get_chart_of_accounts and
get_company_info. There is no create, update,
delete, post, pay or send tool to call - the
fence is the tools/list itself, not a promise
checked later.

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


_TOOLS = {
    "get_chart_of_accounts": _tool_chart,
    "get_company_info": _tool_company,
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

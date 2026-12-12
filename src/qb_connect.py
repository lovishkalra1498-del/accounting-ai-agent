"""v73: QuickBooks SANDBOX connection helpers - MCP Stage 2.

The OAuth 2.0 half of the QuickBooks sandbox plug
(the protocol half is src/mcp_client.py + the MCP
server in src/qb_mcp_server.py; the tool half is
get_chart_of_accounts in src/tools.py).

SANDBOX ONLY - Lovish's confirmed Dec 11 decision:
no production keys, no real company data, ever.
This module builds the Intuit authorize URL and
exchanges / refreshes tokens against Intuit's
OAuth platform. The QuickBooks *data* calls live
in the MCP server and are pinned to the sandbox
host there. The token endpoint
(oauth.platform.intuit.com) is Intuit's shared
OAuth platform for both environments - the
sandbox-ness of the connection comes from the
sandbox app keys the owner creates, which is why
the setup steps insist on the Sandbox keys.

Secrets handling: the three values the owner
pastes into the app's Secrets - QB_CLIENT_ID,
QB_CLIENT_SECRET, QB_REDIRECT_URI - are read by
app.py from st.secrets and handed to this module
as a plain mapping. Nothing here writes a secret
or a token to disk, to a log, or into the audit
log; tokens live in the app session only.

HTTP seam: the token calls take an injectable
http_post(url, data_bytes, headers) ->
(status, parsed_json) so the test battery runs
fully offline. The default implementation is
urllib from the standard library - this module
adds no dependency.
"""

import base64
import json
import os
import urllib.parse
import urllib.request

AUTHORIZE_URL = "https://appcenter.intuit.com/connect/oauth2"
TOKEN_URL = ("https://oauth.platform.intuit.com"
             "/oauth2/v1/tokens/bearer")
SCOPE = "com.intuit.quickbooks.accounting"

SECRET_KEYS = ("QB_CLIENT_ID", "QB_CLIENT_SECRET",
               "QB_REDIRECT_URI")


class QBConnectError(Exception):
    """A connect step failed. Messages never carry
    the client secret or any token."""


def _oauth_base():
    """The token endpoint. A loopback override
    (QB_OAUTH_BASE_URL) is honoured ONLY for
    http://127.0.0.1 / http://localhost - it is the
    test battery's seam; any other value is ignored
    and the real Intuit host is used."""
    override = os.environ.get("QB_OAUTH_BASE_URL", "")
    if override.startswith("http://127.0.0.1") \
            or override.startswith("http://localhost"):
        return override.rstrip("/")
    return "https://oauth.platform.intuit.com"


def token_url():
    return _oauth_base() + "/oauth2/v1/tokens/bearer"


def config_from_secrets(secrets):
    """Pull the three QB values out of a mapping
    (st.secrets in the app, a plain dict in tests).
    Defensive by design: any read problem, missing
    key, or non-string value simply means 'not
    configured' - this must never crash the app."""
    cfg = {}
    for key in SECRET_KEYS:
        value = None
        try:
            if secrets is not None:
                getter = getattr(secrets, "get", None)
                if getter is not None:
                    value = getter(key)
                else:
                    value = secrets[key]
        except Exception:
            value = None
        if isinstance(value, str) and value.strip():
            cfg[key] = value.strip()
    return cfg


def missing_keys(cfg):
    return [k for k in SECRET_KEYS if not cfg.get(k)]


def is_configured(cfg):
    return not missing_keys(cfg)


def build_authorize_url(cfg, state):
    """The Intuit sandbox sign-in URL the Settings
    page links to. response_type=code, the
    QuickBooks Online Accounting scope, the owner's
    redirect URI, and the CSRF state the app checks
    on return."""
    params = {
        "client_id": cfg["QB_CLIENT_ID"],
        "scope": SCOPE,
        "redirect_uri": cfg["QB_REDIRECT_URI"],
        "response_type": "code",
        "state": str(state),
    }
    return AUTHORIZE_URL + "?" + urllib.parse.urlencode(params)


def _default_http_post(url, data, headers):
    req = urllib.request.Request(url, data=data,
                                 headers=headers,
                                 method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = resp.read().decode("utf-8", "replace")
            return resp.status, json.loads(body or "{}")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        try:
            parsed = json.loads(body or "{}")
        except Exception:
            parsed = {"error": body[:200]}
        return exc.code, parsed


def _token_request(params, cfg, http_post=None):
    post = http_post or _default_http_post
    basic = base64.b64encode(
        ("%s:%s" % (cfg["QB_CLIENT_ID"],
                    cfg["QB_CLIENT_SECRET"]))
        .encode("utf-8")).decode("ascii")
    headers = {
        "Authorization": "Basic " + basic,
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
    }
    data = urllib.parse.urlencode(params).encode("utf-8")
    status, payload = post(token_url(), data, headers)
    if status != 200 or not payload.get("access_token"):
        err = (payload.get("error_description")
               or payload.get("error")
               or "HTTP %s" % status)
        raise QBConnectError(
            "Intuit's token step failed: %s" % err)
    return {
        "access_token": payload.get("access_token"),
        "refresh_token": payload.get("refresh_token"),
        "expires_in": payload.get("expires_in"),
        "refresh_expires_in":
            payload.get("x_refresh_token_expires_in"),
        "token_type": payload.get("token_type"),
    }


def exchange_code(code, cfg, http_post=None):
    """Authorization code -> the session's first
    token pair (called once, on the OAuth return)."""
    return _token_request({
        "grant_type": "authorization_code",
        "code": str(code),
        "redirect_uri": cfg["QB_REDIRECT_URI"],
    }, cfg, http_post=http_post)


def refresh_access_token(refresh_token, cfg, http_post=None):
    """Refresh token -> a fresh pair. Intuit rotates
    the refresh token too, so callers must keep the
    whole returned dict."""
    return _token_request({
        "grant_type": "refresh_token",
        "refresh_token": str(refresh_token),
    }, cfg, http_post=http_post)

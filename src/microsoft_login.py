"""v95 - let any Microsoft account sign in (Outlook.com, work, school).

Why this file exists
--------------------
Mira uses Microsoft's shared "common" address so that personal
Outlook accounts AND work/school accounts can sign in. On that
address Microsoft publishes its issuer as a template:

    https://login.microsoftonline.com/{tenantid}/v2.0

but every real sign-in carries the user's own tenant ID there. The
sign-in library compares the two as plain text, they never match,
and every login is refused with "invalid_claim: iss".

What it does
------------
Replaces that one text comparison, and only when the issuer is
exactly Microsoft's template. The token's issuer must be Microsoft's
address with the same tenant ID the token itself carries in "tid".
Signature, audience, expiry and nonce checks are untouched, and
Google (or any other provider) never reaches this code.

Secrets need one more line for the same reason. Before a login
starts, Authlib 1.10 also checks the issuer against the address, and
its documented answer for a provider like this is to name the issuer:

    [auth.microsoft]
    issuer = "https://login.microsoftonline.com/{tenantid}/v2.0"

(typed exactly like that, with the words {tenantid}).

It hooks a library method, so requirements.txt pins the Authlib
version. Re-test sign-in before changing that pin.
"""

import re

_TEMPLATE = "https://login.microsoftonline.com/{tenantid}/v2.0"
_GUID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def issuer_is_valid(claims, issuer):
    """True only for Microsoft's issuer with the token's own tenant."""
    tenant = claims.get("tid")
    if not isinstance(tenant, str) or not isinstance(issuer, str):
        return False
    if not _GUID.fullmatch(tenant):
        return False
    return issuer == _TEMPLATE.replace("{tenantid}", tenant)


def settings_ok(block):
    """False when a shared Microsoft address lacks its issuer line."""
    url = str(block.get("server_metadata_url") or "")
    if "/common/" in url or "/organizations/" in url:
        return block.get("issuer") == _TEMPLATE
    return True


def install():
    """Apply once per server process. Safe to call on every rerun.

    Returns False (and changes nothing) if Authlib is not installed.
    """
    try:
        from authlib.integrations.starlette_client import (
            StarletteOAuth2App)
    except Exception:
        return False
    if getattr(StarletteOAuth2App, "_mira_ms_issuer", False):
        return True
    original = StarletteOAuth2App.parse_id_token

    async def parse_id_token(self, token, nonce, claims_options=None,
                             claims_cls=None, leeway=120):
        if claims_options is None:
            metadata = await self.load_server_metadata()
            if metadata.get("issuer") == _TEMPLATE:
                claims_options = {"iss": {
                    "essential": True, "validate": issuer_is_valid}}
        return await original(
            self, token, nonce, claims_options=claims_options,
            claims_cls=claims_cls, leeway=leeway)

    StarletteOAuth2App.parse_id_token = parse_id_token
    StarletteOAuth2App._mira_ms_issuer = True
    return True

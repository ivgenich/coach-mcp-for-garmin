"""owner_auth's consent page: its pages, the browser cookie, and GET and POST /consent."""

from __future__ import annotations

import html
import json
import secrets
from typing import Any, Dict, Optional, Tuple

from mcp.server.auth.provider import construct_redirect_uri
from pydantic import AnyUrl, ValidationError
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

import auth_config
import secure_form
from auth_store import AuthStore, hash_secret

from owner_auth.base import (
    CLIENT_NAME_MAX,
    CONSENT_COOKIE_HOST,
    CONSENT_COOKIE_LOCAL,
    CONSENT_MAX_BODY,
    CONSENT_MAX_FIELDS,
    Endpoint,
    SUBJECT,
    _host_of,
    _is_loopback,
    _plain,
    _same_secret,
    approved_scopes,
    log,
)
from owner_auth.provider import OwnerAuth


# --- the consent page -------------------------------------------------------------------

# The page itself, its headers and the form reader are secure_form's, shared with the setup page.
_REDIRECT_HEADERS = {"Cache-Control": "no-store", "Pragma": "no-cache", "Referrer-Policy": "no-referrer"}
HSTS_VALUE = secure_form.HSTS_VALUE  # HSTS on the page where the owner secret is typed (see secure_form)


_WRITE_STYLE = (
    "fieldset{border:1px solid #d9b84a;border-radius:.4rem;margin:1rem 0;padding:.4rem .8rem}"
    "label.check{font-weight:600;margin:.5rem 0}label.check input{width:auto;margin:0 .5rem 0 0}"
)
WRITE_FIELD = "plan_write"


def _page(title: str, body: str, status: int, extra_style: str = "") -> HTMLResponse:
    return secure_form.page(title, body, status, extra_style)


def _expired_page() -> HTMLResponse:
    return _page(
        "Sign-in link expired",
        "<p>This sign-in link expired or was already used. Start again from your Claude app.</p>",
        400,
    )


def _message_page(status: int, title: str, text: str) -> HTMLResponse:
    return _page(title, f"<p>{html.escape(text)}</p>", status)


def _other_browser_page() -> HTMLResponse:
    return _page(
        "Open the sign-in in the same browser",
        "<p>This sign-in link works only in the browser that started it. If you started it, start again "
        "from your Claude app in this browser. If someone sent you this link, close this page.</p>",
        403,
    )


def consent_cookie_name(public_url: str, pending_id: str) -> str:
    """One cookie per sign-in, so two sign-ins started in one browser both work: the name ends in 12 hex
    characters of the pending id's SHA-256 (the value is what proves the browser)."""
    base = CONSENT_COOKIE_HOST if public_url.startswith("https://") else CONSENT_COOKIE_LOCAL
    return f"{base}_{hash_secret(pending_id)[:12]}"


def consent_cookie(public_url: str, pending_id: str, value: str, max_age: int) -> str:
    """The Set-Cookie value of one sign-in's browser cookie (Max-Age 0 removes it)."""
    secure = "; Secure" if public_url.startswith("https://") else ""
    name = consent_cookie_name(public_url, pending_id)
    return f"{name}={value}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Lax{secure}"


def _same_browser(auth: OwnerAuth, request: Request, pending_id: str) -> bool:
    given = request.cookies.get(consent_cookie_name(auth.config.public_url, pending_id)) or ""
    return bool(given) and _same_secret(given, auth.provider.browser_binding(pending_id))


def _ended(auth: OwnerAuth, pending_id: str, response: Response) -> Response:
    # The sign-in is over: the browser drops its cookie.
    response.headers.append("set-cookie", consent_cookie(auth.config.public_url, pending_id, "", 0))
    return response


def _redirect(url: str) -> RedirectResponse:
    # 303 after a POST that carried a credential (RFC 9700 section 4.12).
    return RedirectResponse(url, status_code=303, headers=dict(_REDIRECT_HEADERS))


def _started(seconds: float) -> str:
    minutes = int(max(seconds, 0) // 60)
    if minutes == 0:
        return "Started less than a minute ago."
    return f"Started {minutes} minute{'' if minutes == 1 else 's'} ago."


def _client_name(store: AuthStore, client_id: str) -> Tuple[bool, Optional[str]]:
    """(client exists, its client_name) without parsing secrets into any error."""
    info = store.get_client(client_id)
    if info is None:
        return False, None
    try:
        name = json.loads(info).get("client_name")
    except (ValueError, AttributeError):
        return True, None
    return True, name if isinstance(name, str) else None


def _form_page(
    auth: OwnerAuth,
    pending_id: str,
    row: Dict[str, Any],
    client_name: Optional[str],
    error: Optional[str] = None,
    status: int = 200,
) -> HTMLResponse:
    redirect_uri = row["redirect_uri"]
    target = _host_of(redirect_uri)
    try:
        loopback = _is_loopback(AnyUrl(redirect_uri))
    except ValidationError:
        loopback = False
    if loopback:
        where = (
            f'<p class="warn">This sign-in returns to a program on this computer (<b>{html.escape(target)}</b>), '
            "such as Claude Code. Approve only if you started it here just now.</p>"
        )
    else:
        where = (
            f"<p>After you approve, your browser goes back to <b>{html.escape(target)}</b>, and the account there "
            "that started this sign-in gets access, even if it is not yours.</p>"
        )
    name = _plain(client_name, CLIENT_NAME_MAX) if client_name and client_name.strip() else "an app with no name"
    started = _started(auth.provider.clock() - row["created_at"])
    alert = f'<p class="error" role="alert">{html.escape(error)}</p>' if error else ""
    writes = auth.provider.writes_offered()
    if writes:
        access = "This gives read-only access to your Garmin data on this server, unless you tick the box below."
        write_box = (
            "<fieldset>"
            f'<label class="check"><input type="checkbox" name="{WRITE_FIELD}" value="yes">'
            "Also allow this app to change my Garmin calendar</label>"
            '<p class="small">With the box ticked, this app may add training-plan workouts to your Garmin '
            "Connect calendar and remove the ones this server added, after you confirm each change in the "
            "conversation. Leave it empty for read-only access, for example for a daily report.</p>"
            "</fieldset>"
        )
    else:
        access, write_box = "This gives read-only access to your Garmin data on this server.", ""
    body = (
        f"<p>You are signing in to <b>{html.escape(auth.config.host)}</b>.</p>"
        f"<p>App: <b>{html.escape(name)}</b> (not verified)</p>"
        f"{where}"
        f"<p>{started} {access}</p>"
        "<p>Approve only a sign-in you started yourself just now. If someone sent you this link, press Deny.</p>"
        f"{alert}"
        f'<form method="post" action="{html.escape(auth_config.CONSENT_PATH)}">'
        f'<input type="hidden" name="req" value="{html.escape(pending_id)}">'
        f"{write_box}"
        '<label for="username">Username</label>'
        f'<input id="username" name="username" value="{SUBJECT}" autocomplete="username" readonly>'
        '<label for="secret">Owner secret</label>'
        '<input id="secret" type="password" name="secret" autocomplete="current-password" required autofocus>'
        '<button type="submit" name="action" value="approve">Approve</button>'
        '<button type="submit" name="action" value="deny" formnovalidate>Deny</button>'
        "</form>"
        '<p class="small">The owner secret is set on the server as OWNER_SECRET.</p>'
    )
    return _page("Sign in", body, status, _WRITE_STYLE if writes else "")


def _consent_endpoint(auth: OwnerAuth) -> Endpoint:
    store = auth.provider.store

    https = auth.config.public_url.startswith("https://")

    async def consent(request: Request) -> Response:
        if request.method in ("GET", "HEAD"):
            response = _consent_get(auth, store, request)
        else:
            response = await _consent_post(auth, store, request)
        if https:
            response.headers["Strict-Transport-Security"] = HSTS_VALUE
        return response

    return consent


def _consent_get(auth: OwnerAuth, store: AuthStore, request: Request) -> Response:
    pending_id = request.query_params.get("req") or ""
    row = store.get_pending(hash_secret(pending_id)) if pending_id else None
    if row is None:
        return _expired_page()
    exists, name = _client_name(store, row["client_id"])
    if not exists:
        return _expired_page()
    if not _same_browser(auth, request, pending_id):
        return _other_browser_page()
    return _form_page(auth, pending_id, row, name)


async def _consent_post(auth: OwnerAuth, store: AuthStore, request: Request) -> Response:
    # 1. Size: custom routes get no SDK body limit (Caddy also caps /consent at 16 KB).
    try:
        body = await secure_form.read_body(request, CONSENT_MAX_BODY)
    except secure_form.FormError as exc:
        if exc.kind == secure_form.TOO_LARGE:
            return _message_page(413, "Request too large", "The form was too large.")
        return _message_page(400, "Bad request", "The form did not arrive in full.")
    # 2. Only a plain HTML form post.
    if not secure_form.form_media_ok(request):
        return _message_page(400, "Bad request", "Send the sign-in form from the page.")
    # 3. A browser marks a form posted from another site.
    if not secure_form.fetch_site_ok(
        request.headers.get("sec-fetch-site"), None, auth.config.public_url, allow_none=True, origin_fallback=False
    ):
        return _message_page(403, "Refused", "A sign-in form posted from another site is refused.")
    # 4. Parse.
    try:
        fields = secure_form.parse_fields(body, CONSENT_MAX_FIELDS)
    except secure_form.FormError:
        return _message_page(400, "Bad request", "Send the sign-in form from the page.")

    def first(name: str) -> Optional[str]:
        return secure_form.first(fields, name)

    pending_id, action, secret = first("req") or "", first("action"), first("secret") or ""
    pending_hash = hash_secret(pending_id)
    # 5. The request must still be waiting.
    row = store.get_pending(pending_hash) if pending_id else None
    if row is None:
        return _expired_page()
    # 6. Only in the browser that started the sign-in (the cookie the /authorize answer set).
    if not _same_browser(auth, request, pending_id):
        log.warning("consent: refused, the browser did not start this sign-in")
        return _other_browser_page()
    # 7. Deny needs no secret.
    if action == "deny":
        taken = store.take_pending(pending_hash)
        if taken is None:
            return _expired_page()
        log.info("consent: denied for client %s", taken["client_id"])
        return _ended(
            auth,
            pending_id,
            _redirect(
                construct_redirect_uri(
                    taken["redirect_uri"], error="access_denied", state=taken["state"], iss=auth.config.public_url
                )
            ),
        )
    # 8. A scripted submit without the button still approves.
    if action is None and secret:
        action = "approve"
    if action != "approve":
        return _message_page(400, "Bad request", "Press Approve or Deny on the sign-in page.")
    # 9. Wrong secret: three strikes end the request and tell the app.
    if not _same_secret(secret, auth.config.owner_secret):
        counted = store.pending_failure(pending_hash, max_failures=auth_config.MAX_SECRET_FAILURES)
        if counted is None:
            return _expired_page()
        failures, failed_row, deleted = counted
        log.warning("consent: wrong owner secret (%d of %d)", failures, auth_config.MAX_SECRET_FAILURES)
        if deleted:
            return _ended(
                auth,
                pending_id,
                _redirect(
                    construct_redirect_uri(
                        failed_row["redirect_uri"],
                        error="access_denied",
                        state=failed_row["state"],
                        iss=auth.config.public_url,
                    )
                ),
            )
        _, name = _client_name(store, failed_row["client_id"])
        return _form_page(auth, pending_id, failed_row, name, error="Wrong secret.", status=403)
    # 10. Approved: take the request and mint the code in one transaction. plan:write only from
    #    the box, and only while the page offers it (PLAN_WRITES is read again here).
    write = first(WRITE_FIELD) == "yes" and auth.provider.writes_offered()
    code = "ac_" + secrets.token_urlsafe(32)
    taken = store.approve_pending(
        pending_hash,
        code_hash=hash_secret(code),
        code_ttl=auth_config.CODE_TTL,
        scopes=approved_scopes(row["scopes"], write),
        write_consent=write,
    )
    if taken is None:
        return _expired_page()
    log.info("consent: approved for client %s%s", taken["client_id"], " with plan:write" if write else "")
    # The OAuth parameters come from the stored request, never from the form. iss (RFC 9207) is the
    # issuer exactly as the metadata names it: AuthSettings keeps PUBLIC_URL's spelling (build()).
    return _ended(
        auth,
        pending_id,
        _redirect(
            construct_redirect_uri(taken["redirect_uri"], code=code, state=taken["state"], iss=auth.config.public_url)
        ),
    )

"""The hardened HTML page and the form reader that /consent and /setup share.

owner_auth/consent.py (the consent page) and setup_page.py (the setup page) both serve
a page where the owner types a secret, so both use one implementation of:

    page()            a whole HTML document with the page headers: no-store,
                      no framing, nosniff, no referrer and a Content Security
                      Policy that allows nothing but the page's own inline
                      style (no script, no image, no font, no connection)
    read_body()       the POST body under a size cap (custom routes get no
                      SDK body limit)
    form_media_ok()   only a plain HTML form post
    parse_fields()    the fields, under a field-count cap
    fetch_site_ok()   the Fetch Metadata check, with an optional Origin
                      fallback (pure: it takes the header values)

Nothing here builds a URL or makes a decision from the request's Host or
X-Forwarded-* headers; the caller passes PUBLIC_URL's origin. Nothing here
logs.
"""

from __future__ import annotations

import html
from typing import Dict, List, Mapping, Optional
from urllib.parse import parse_qs

from starlette.requests import ClientDisconnect, Request
from starlette.responses import HTMLResponse

import auth_config

CONSENT_CSP = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; frame-ancestors 'none'"  # no form-action
# The setup page only ever posts to and redirects within this server, so it also pins form-action (the
# consent page cannot: its approval redirects to the Claude app's callback).
SETUP_CSP = CONSENT_CSP + "; form-action 'self'"

PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": CONSENT_CSP,
}
# HSTS on the page where the owner secret is typed, when PUBLIC_URL is https (Railway, a tunnel, the
# Docker HTTPS edge): a browser that saw it never sends a plain-http request to this host again, so an
# on-path attacker cannot keep it on http and serve a copy of the page. One year, no includeSubDomains
# and no preload: the host may be a subdomain of a domain the owner uses for other things. A loopback
# http PUBLIC_URL (a local run) gets none; browsers ignore it over http anyway.
HSTS_VALUE = "max-age=31536000"

STYLE = (
    "body{font:16px/1.5 system-ui,-apple-system,'Segoe UI',sans-serif;max-width:34rem;margin:2rem auto;"
    "padding:0 1rem;color:#1b1b1b;background:#fff}"
    "h1{font-size:1.4rem;margin:0 0 1rem}"
    ".warn{background:#fff4cc;border:1px solid #d9b84a;padding:.6rem .8rem;border-radius:.4rem}"
    ".error{color:#a30000;font-weight:600}.small{color:#555;font-size:.9rem}"
    "label{display:block;margin:.9rem 0 .25rem;font-weight:600}"
    "input{width:100%;box-sizing:border-box;padding:.55rem;font-size:1rem}"
    "button{padding:.6rem 1.3rem;margin:1.1rem .6rem 0 0;font-size:1rem;cursor:pointer}"
    "@media (prefers-color-scheme:dark){body{color:#eee;background:#151515}"
    ".warn{background:#3a3214;border-color:#7d6a28}.error{color:#ff8a8a}.small{color:#aaa}}"
)

TOO_LARGE, DISCONNECTED, NOT_A_FORM = "too_large", "disconnected", "not_a_form"


class FormError(Exception):
    """A POST body that is not the page's form: `kind` is TOO_LARGE (413), DISCONNECTED or NOT_A_FORM (400)."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.status = 413 if kind == TOO_LARGE else 400
        super().__init__(kind)


def page(
    title: str,
    body: str,
    status: int,
    extra_style: str = "",
    *,
    csp: str = CONSENT_CSP,
    extra_headers: Optional[Mapping[str, str]] = None,
    head: str = "",
) -> HTMLResponse:
    """One HTML document: `title` (escaped here) as the title and the heading, `body` as HTML the caller
    already escaped, with the page headers. `csp` replaces the policy, `extra_headers` adds headers, `head`
    is extra HTML for <head> (the caller's own fixed markup, never request data)."""
    doc = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"{head}"
        f"<title>{html.escape(title)}</title><style>{STYLE}{extra_style}</style></head>"
        f"<body><main><h1>{html.escape(title)}</h1>{body}</main></body></html>"
    )
    headers = dict(PAGE_HEADERS)
    headers["Content-Security-Policy"] = csp
    if extra_headers:
        headers.update(extra_headers)
    return HTMLResponse(doc, status_code=status, headers=headers)


async def read_body(request: Request, max_body: int) -> bytes:
    """The request body, at most `max_body` bytes. FormError(TOO_LARGE) past that (from the declared length
    before anything is read, else while reading); FormError(DISCONNECTED) when the browser went away."""
    declared = request.headers.get("content-length")
    if declared is not None and declared.strip().isdigit() and int(declared) > max_body:
        raise FormError(TOO_LARGE)
    body = bytearray()
    try:
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > max_body:
                raise FormError(TOO_LARGE)
    except ClientDisconnect:
        # The browser went away mid-form: nobody reads the answer, and a traceback in the log would help
        # no one.
        raise FormError(DISCONNECTED) from None
    return bytes(body)


def form_media_ok(request: Request) -> bool:
    """True for a plain HTML form post (application/x-www-form-urlencoded, parameters ignored)."""
    media_type = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    return media_type == "application/x-www-form-urlencoded"


def parse_fields(body: bytes, max_fields: int) -> Dict[str, List[str]]:
    """The form's fields (blank values kept). FormError(NOT_A_FORM) for more than `max_fields` fields."""
    try:
        return parse_qs(body.decode("utf-8", "surrogateescape"), keep_blank_values=True, max_num_fields=max_fields)
    except ValueError:
        raise FormError(NOT_A_FORM) from None


def first(fields: Mapping[str, List[str]], name: str) -> Optional[str]:
    values = fields.get(name)
    return values[0] if values else None


def fetch_site_ok(
    site: Optional[str], origin: Optional[str], public_url: str, *, allow_none: bool, origin_fallback: bool
) -> bool:
    """Whether a POST with this Sec-Fetch-Site and Origin header may be a form the page itself posted.

    With Sec-Fetch-Site: only "same-origin" passes, and "none" (a typed URL, a bookmark) when `allow_none`.
    "same-site" is refused: on a custom domain a sibling subdomain is same-site.
    Without it (an old browser, a script): the consent page (`origin_fallback` False) lets the request
    through, as it always has; the setup page (`origin_fallback` True) needs an Origin header equal to
    `public_url`, PUBLIC_URL's origin as auth_config spells it. "null", a missing Origin, another port or
    another scheme are refused. Pure: `public_url` never comes from the request."""
    if site is not None:
        value = site.strip().lower()
        return value == "same-origin" or (allow_none and value == "none")
    if not origin_fallback:
        return True
    return origin is not None and auth_config.normal_origin(origin.strip()) == public_url

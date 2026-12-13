"""owner_auth's ASGI middleware: the /register body filter, the Origin check on /mcp, the RFC 9207
issuer and the consent browser cookie."""

from __future__ import annotations

import json
from collections import deque
from typing import Any, Callable, Deque, Iterable, List, Optional, Sequence, Set, Tuple
from urllib.parse import parse_qs, quote, urlsplit

import auth_config
from auth_http import Message, Receive, Scope, Send, client_ip, eviction_key

from owner_auth.base import LOG_VALUE_MAX, REGISTRATION_BUCKET, REGISTRATION_MAX_BODY, _cut, _plain, log
from owner_auth.consent import consent_cookie


# --- /register body filter (ASGI) -------------------------------------------------------------


class RegistrationFilter:
    """Narrows a dynamic client registration to what this server grants, before
    the SDK validates it (RFC 7591 section 3.2.1 lets the server replace values):

    - grant_types: with authorization_code present, exactly authorization_code and
      refresh_token (claude.ai asks for the jwt-bearer grant too, which the SDK refuses)
    - token_endpoint_auth_method: client_secret_basic becomes client_secret_post
      (the SDK needs client_id in the /token form even with a Basic header)
    - scope: only valid scopes; none left means the field goes (default offline_access)

    A body over max_body bytes (counted as streamed) gets 413. A body that is
    not a JSON object passes unchanged (the SDK answers 400). One INFO line
    records what was asked for; the response (it holds the client secret) is
    never looked at. While the SDK handles the registration, REGISTRATION_BUCKET
    names the caller's address bucket (auth_http.eviction_key of client_ip).
    """

    def __init__(
        self,
        app: Any,
        *,
        allowed_grants: Sequence[str] = auth_config.GRANT_TYPES,
        valid_scopes: Sequence[str] = auth_config.VALID_SCOPES,
        max_body: int = REGISTRATION_MAX_BODY,
    ) -> None:
        self.app = app
        self.allowed_grants = tuple(allowed_grants)
        self.valid_scopes = tuple(valid_scopes)
        self.max_body = int(max_body)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http" or scope.get("method") != "POST" or scope.get("path") != "/register":
            await self.app(scope, receive, send)
            return
        mark = REGISTRATION_BUCKET.set(eviction_key(client_ip(scope)))
        try:
            await self._filter(scope, receive, send)
        finally:
            REGISTRATION_BUCKET.reset(mark)

    async def _filter(self, scope: Scope, receive: Receive, send: Send) -> None:
        declared = _content_length(scope)
        if declared is not None and declared > self.max_body:
            await _registration_too_large(send)
            return
        body = bytearray()
        trailing = None
        complete = False
        while True:
            message = await receive()
            if message.get("type") != "http.request":
                trailing = message
                break
            body.extend(message.get("body", b""))
            if len(body) > self.max_body:  # counted as streamed, not from Content-Length
                await _registration_too_large(send)
                return
            if not message.get("more_body", False):
                complete = True
                break
        if not complete:
            # The client went away mid-body: hand on what arrived, unchanged.
            queued: List[Message] = [{"type": "http.request", "body": bytes(body), "more_body": True}]
            if trailing is not None:
                queued.append(trailing)
            await self.app(scope, _replaying(receive, queued), send)
            return
        rewritten = self._rewrite(bytes(body))
        if rewritten is not None:
            body = bytearray(rewritten)
            scope = dict(scope)
            scope["headers"] = [
                (k, v)
                for k, v in scope.get("headers", [])
                if k.lower() not in (b"content-length", b"transfer-encoding")
            ]
            scope["headers"].append((b"content-length", str(len(body)).encode("ascii")))
        # Replay the body once, then pass receive() through so http.disconnect still arrives.
        await self.app(
            scope, _replaying(receive, [{"type": "http.request", "body": bytes(body), "more_body": False}]), send
        )

    def _rewrite(self, body: bytes) -> Optional[bytes]:
        """The narrowed body, or None to pass the original unchanged."""
        try:
            data = json.loads(body.decode("utf-8"))
        except (ValueError, RecursionError):  # not UTF-8, not JSON, or nested too deep
            return None
        if not isinstance(data, dict):
            return None
        asked_grants = data.get("grant_types")
        asked_method = data.get("token_endpoint_auth_method")
        asked_scope = data.get("scope")
        dropped: List[str] = []
        changed: List[str] = []

        if isinstance(asked_grants, list) and "authorization_code" in asked_grants:
            grants = list(self.allowed_grants)  # exactly these two
            dropped += [f"grant {g}" for g in asked_grants if g not in grants]
            if asked_grants != grants:
                data["grant_types"] = grants
                if any(g not in asked_grants for g in grants):
                    changed.append("grant_types")
        if asked_method == "client_secret_basic":  # the SDK needs client_id in the /token form
            data["token_endpoint_auth_method"] = "client_secret_post"
            changed.append("client_secret_basic->client_secret_post")
        if isinstance(asked_scope, str):
            kept: List[str] = []
            for token in asked_scope.split():
                if token in self.valid_scopes:
                    if token not in kept:
                        kept.append(token)
                else:
                    dropped.append(f"scope {token}")
            if kept:
                data["scope"] = " ".join(kept)
            else:
                del data["scope"]  # the SDK then assigns the default scopes

        uris = data.get("redirect_uris")
        hosts = [_origin_of(u) for u in uris[:10]] if isinstance(uris, list) else None
        log.info(
            "dcr: request client_name=%s auth_method=%s grant_types=%s scope=%s redirect_hosts=%s "
            "dropped=%s rewritten=%s",
            _cut(data.get("client_name")),
            _cut(asked_method),
            _cut(asked_grants),
            _cut(asked_scope),
            _cut(hosts),
            _cut(dropped),
            _cut(changed),
        )
        try:
            return json.dumps(data, ensure_ascii=False).encode("utf-8")
        except (ValueError, TypeError, RecursionError):
            return None


def _origin_of(uri: Any) -> str:
    """scheme://host[:port] of a requested redirect URI, for the dcr log line."""
    if not isinstance(uri, str):
        return "?"
    try:
        parts = urlsplit(uri)
        host = parts.netloc.rpartition("@")[2]
    except ValueError:
        return "?"
    return f"{parts.scheme}://{host}" if host else f"{parts.scheme}:"


def _content_length(scope: Scope) -> Optional[int]:
    for name, value in scope.get("headers", []):
        if name.lower() == b"content-length":
            try:
                return int(value)
            except ValueError:
                return None
    return None


def _replaying(receive: Receive, messages: List[Message]) -> Receive:
    queue: Deque[Message] = deque(messages)

    async def replay() -> Message:
        if queue:
            return queue.popleft()
        return await receive()

    return replay


async def _registration_too_large(send: Send) -> None:
    body = b'{"error":"invalid_client_metadata","error_description":"registration request too large"}'
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
                (b"cache-control", b"no-store"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


# --- the Origin check on /mcp (ASGI) ----------------------------------------------------------


ORIGIN_REFUSED_BODY = b'{"error":"forbidden","error_description":"Origin not allowed"}'
ORIGIN_LOG_MAX = 50  # distinct refused origins logged per process, so a flood cannot fill the log


class OriginCheck:
    """The MCP spec's Origin rule for /mcp (Streamable HTTP): a request that carries an Origin
    header gets 403 unless the origin is allowed (`allowed`: PUBLIC_URL's, Claude's web apps and
    ALLOWED_ORIGINS, as auth_config.normal_origin spells them). A request without Origin passes:
    Claude's backend, Claude Code and other programs send none; a browser always does.

    Origin is then removed before the SDK sees the request. The server listens on 127.0.0.1, so
    the SDK's own DNS-rebinding guard allows only loopback origins and would refuse every allowed
    one; its Host half still runs (Caddy presents the loopback Host). enabled=False (ORIGIN_CHECK=off)
    skips the check and only removes the header, as Caddy did before this check existed.

    Only /mcp: the OAuth endpoints are meant for cross-origin use (the SDK answers CORS there), and
    /consent refuses a form posted from another site by Sec-Fetch-Site.
    """

    def __init__(self, app: Any, *, allowed: Iterable[str] = frozenset(), enabled: bool = True) -> None:
        self.app = app
        self.allowed = frozenset(allowed)
        self.enabled = bool(enabled)
        self._logged: Set[str] = set()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http" or scope.get("path") not in (auth_config.MCP_PATH, auth_config.MCP_PATH + "/"):
            await self.app(scope, receive, send)
            return
        headers = scope.get("headers", [])
        origins = [value for name, value in headers if name.lower() == b"origin"]
        if not origins:
            await self.app(scope, receive, send)
            return
        if self.enabled:
            refused = [raw for raw in origins if auth_config.normal_origin(raw.decode("latin-1")) not in self.allowed]
            if refused:
                self._log_refused(refused[0].decode("latin-1"))
                await send(
                    {
                        "type": "http.response.start",
                        "status": 403,
                        "headers": [
                            (b"content-type", b"application/json"),
                            (b"content-length", str(len(ORIGIN_REFUSED_BODY)).encode("ascii")),
                            (b"cache-control", b"no-store"),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": ORIGIN_REFUSED_BODY})
                return
        scope = dict(scope)
        scope["headers"] = [(name, value) for name, value in headers if name.lower() != b"origin"]
        await self.app(scope, receive, send)

    def _log_refused(self, origin: str) -> None:
        shown = _plain(origin, LOG_VALUE_MAX)
        if shown in self._logged or len(self._logged) >= ORIGIN_LOG_MAX:
            return
        self._logged.add(shown)
        log.warning("mcp: refused a request from origin %r (not PUBLIC_URL, Claude or ALLOWED_ORIGINS)", shown)


# --- RFC 9207: the issuer in authorization responses (ASGI) ---------------------------------------


METADATA_PATH = "/.well-known/oauth-authorization-server"
ISS_SUPPORTED = "authorization_response_iss_parameter_supported"


class IssuerParameter:
    """RFC 9207 for the parts the SDK serves itself:

    - GET /.well-known/oauth-authorization-server: adds
      "authorization_response_iss_parameter_supported": true to the SDK's JSON;
    - /authorize: an error redirect back to the client (the SDK's own) gets iss=<issuer>.
      The success answer goes to /consent, which is no authorization response; /consent adds
      iss to its redirects itself.

    `issuer` must be the metadata's issuer exactly (PUBLIC_URL; build() checks the SDK keeps it).
    """

    def __init__(self, app: Any, *, issuer: str, consent_url: str) -> None:
        self.app = app
        self.issuer = issuer
        self.consent_url = consent_url
        self._iss = ("iss=" + quote(issuer, safe="")).encode("ascii")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        path, method = scope.get("path"), scope.get("method")
        if path == METADATA_PATH and method == "GET":
            await self.app(scope, receive, self._metadata_sender(send))
        elif path == "/authorize":
            await self.app(scope, receive, self._authorize_sender(send))
        else:
            await self.app(scope, receive, send)

    def _authorize_sender(self, send: Send) -> Send:
        async def sender(message: Message) -> None:
            if message.get("type") == "http.response.start" and message.get("status") in (302, 303):
                headers = [
                    (name, self._with_iss(value) if name.lower() == b"location" else value)
                    for name, value in message.get("headers", [])
                ]
                message = {**message, "headers": headers}
            await send(message)

        return sender

    def _with_iss(self, location: bytes) -> bytes:
        text = location.decode("latin-1")
        if text.startswith(self.consent_url + "?") or "#" in text:
            return location
        query = urlsplit(text).query
        if any(part.split("=", 1)[0] == "iss" for part in query.split("&")):
            return location
        return location + (b"&" if query else b"?") + self._iss

    def _metadata_sender(self, send: Send) -> Send:
        start: Optional[Message] = None
        body = bytearray()

        async def sender(message: Message) -> None:
            nonlocal start
            kind = message.get("type")
            if kind == "http.response.start" and message.get("status") == 200:
                start = message  # held until the body is complete
                return
            if kind == "http.response.body" and start is not None:
                body.extend(message.get("body", b""))
                if message.get("more_body", False):
                    return
                new_body = self._add_flag(bytes(body))
                headers = [
                    (name, value) for name, value in start.get("headers", []) if name.lower() != b"content-length"
                ]
                headers.append((b"content-length", str(len(new_body)).encode("ascii")))
                await send({**start, "headers": headers})
                await send({"type": "http.response.body", "body": new_body})
                return
            await send(message)

        return sender

    def _add_flag(self, body: bytes) -> bytes:
        try:
            data = json.loads(body.decode("utf-8"))
        except ValueError:
            return body
        if not isinstance(data, dict):
            return body
        data[ISS_SUPPORTED] = True
        return json.dumps(data, separators=(",", ":")).encode("utf-8")


class ConsentBrowserCookie:
    """Ties a consent link to the browser that started the sign-in.

    The SDK answers a good /authorize with a redirect to <consent_url>?req=<pending id>
    (OwnerAuthProvider.authorize). This adds a cookie to that answer whose value is
    `binding(pending id)`, an HMAC under a key only the server holds; /consent refuses
    a request whose cookie is missing or wrong. Someone who starts a sign-in in their own
    browser and sends the owner the consent link gets nothing: the owner's browser has no cookie.
    The /authorize link itself opens once (auth_store.add_pending), so a copy of it opened after
    the first browser did gets an error; a copy no browser opened yet still sets the cookie for
    the owner's browser, which the server cannot tell apart from the owner's own sign-in.
    SameSite=Lax, not Strict: the browser reaches /consent by a redirect from a request that
    Claude's site started, and Strict would leave the cookie out of that first GET.
    """

    def __init__(self, app: Any, *, public_url: str, binding: Callable[[str], str]) -> None:
        self.app = app
        self.public_url = public_url
        self.prefix = public_url + auth_config.CONSENT_PATH + "?"
        self.binding = binding

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") == "http" and scope.get("path") == "/authorize":
            await self.app(scope, receive, self._sender(send))
        else:
            await self.app(scope, receive, send)

    def _sender(self, send: Send) -> Send:
        async def sender(message: Message) -> None:
            if message.get("type") == "http.response.start" and message.get("status") in (302, 303):
                cookie = self._cookie_for(message.get("headers", []))
                if cookie is not None:
                    message = {**message, "headers": [*message.get("headers", []), (b"set-cookie", cookie)]}
            await send(message)

        return sender

    def _cookie_for(self, headers: Sequence[Tuple[bytes, bytes]]) -> Optional[bytes]:
        for name, value in headers:
            if name.lower() != b"location":
                continue
            location = value.decode("latin-1")
            if not location.startswith(self.prefix):
                return None
            pending = parse_qs(location[len(self.prefix) :]).get("req", [""])[0]
            if not pending:
                return None
            value_text = self.binding(pending)
            return consent_cookie(self.public_url, pending, value_text, auth_config.PENDING_TTL).encode("latin-1")
        return None

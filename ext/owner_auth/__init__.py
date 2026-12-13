"""Built-in sign-in: a single-owner OAuth 2.1 server inside this process.

The Python server is both the authorization server and the resource server,
on mcp 2.x's mcp.server.auth. With auth=build(config).settings and
auth_server_provider=build(config).provider, the SDK serves:

    GET      /.well-known/oauth-authorization-server     AS metadata (RFC 8414)
    GET      /.well-known/oauth-protected-resource/mcp   resource metadata (RFC 9728)
    GET|POST /authorize    checks the client, redirect URI, scope and PKCE fields,
                           then calls OwnerAuthProvider.authorize()
    POST     /token        client authentication, code expiry, redirect URI, PKCE
    POST     /register     dynamic client registration (RFC 7591)
    POST     /revoke       RFC 7009
    *        /mcp          a bearer token is required: 401 + WWW-Authenticate otherwise

This module adds what the SDK leaves to the provider:

    /consent               the owner's page: approve with OWNER_SECRET, or deny
    /.well-known/oauth-protected-resource   the resource metadata at the root path too
    redirect allowlist     the claude.ai and claude.com callbacks, ALLOWED_REDIRECT_URIS,
                           and http loopback (127.0.0.1, localhost, [::1]) on any port
    RegistrationFilter     narrows what Claude asks for at /register to what this server
                           grants (two grants, the offline_access scope, client_secret_post),
                           and names the caller's address bucket (an IPv4 address, an IPv6
                           /48), which auth_store keeps with the client for the order a
                           full client table evicts in
    resource binding       every code and token is bound to <PUBLIC_URL>/mcp (RFC 8707)
    tokens                 stored as SHA-256 hashes in auth_store; single-use codes;
                           refresh tokens rotate on every use, and a reused one revokes
                           its grant, except for a 30 s idempotent replay window
                           (kept in memory only: after a restart a reuse revokes)
    static bearer          the optional MCP_BEARER_TOKEN header, for Claude Code or CI
    plan:write             with PLAN_WRITES=on the consent page adds a box that lets the
                           app change the Garmin calendar; the grant gets the plan:write
                           scope only when the owner ticks it (plan_confirm.caller_may_write
                           checks it). A client cannot ask for it at /authorize, and the
                           static bearer never has it. The tick is stored as its own
                           consent row (auth_store write_consent): without it a plan:write
                           in a grant's scopes (an older page copied requested scopes) is
                           dropped when the token is read.
    OriginCheck            /mcp refuses (403) a request whose Origin header is not
                           PUBLIC_URL's, Claude's web apps' or in ALLOWED_ORIGINS
    IssuerParameter        RFC 9207: `iss` on every authorization response, and
                           authorization_response_iss_parameter_supported in the metadata
    ConsentBrowserCookie   the /authorize answer sets a 10-minute cookie (HttpOnly, SameSite=Lax,
                           __Host- and Secure on https), one per sign-in, whose value is an HMAC
                           of the pending id; /consent refuses a request without it, so a consent
                           link works only in the browser that started the sign-in. One
                           /authorize link (client and code challenge) opens once while its
                           sign-in waits or its code is kept: a copy sent to another browser
                           then gets an error. A copy whose sign-in is not waiting (never
                           opened, or ended) still shows the form (see SECURITY.md)

Nothing here logs a secret: not OWNER_SECRET, MCP_BEARER_TOKEN, codes, tokens,
client secrets, state, PKCE values or pending ids.
"""

from __future__ import annotations

import inspect
import os
import secrets
import tempfile
import time
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from mcp.server.auth.json_response import PydanticJSONResponse
from mcp.server.auth.provider import OAuthAuthorizationServerProvider
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import OAuthClientInformationFull, ProtectedResourceMetadata
from starlette.requests import Request
from starlette.responses import Response

import auth_config
from auth_config import AuthConfig
from auth_store import AuthStore
from plan_confirm import WRITE_SCOPE as WRITE_SCOPE

from owner_auth.base import (
    _canonical as _canonical,
    _cut as _cut,
    _exact_redirects as _exact_redirects,
    _host_of as _host_of,
    _is_loopback as _is_loopback,
    _loopback_key as _loopback_key,
    _normal as _normal,
    _plain as _plain,
    _plan_writes_on as _plan_writes_on,
    _S256_CHALLENGE as _S256_CHALLENGE,
    _same_secret as _same_secret,
    _shown_name as _shown_name,
    _split as _split,
    approved_scopes as approved_scopes,
    CLIENT_NAME_MAX as CLIENT_NAME_MAX,
    CONSENT_COOKIE_HOST as CONSENT_COOKIE_HOST,
    CONSENT_COOKIE_LOCAL as CONSENT_COOKIE_LOCAL,
    CONSENT_CSP as CONSENT_CSP,
    CONSENT_MAX_BODY as CONSENT_MAX_BODY,
    CONSENT_MAX_FIELDS as CONSENT_MAX_FIELDS,
    Endpoint as Endpoint,
    log as log,
    LOG_VALUE_MAX as LOG_VALUE_MAX,
    LOOPBACK_URL_HOSTS as LOOPBACK_URL_HOSTS,
    REDIRECT_HELP as REDIRECT_HELP,
    REDIRECT_NO_LONGER_ALLOWED as REDIRECT_NO_LONGER_ALLOWED,
    REGISTRATION_BUCKET as REGISTRATION_BUCKET,
    REGISTRATION_MAX_BODY as REGISTRATION_MAX_BODY,
    REPLAY_MAX_ENTRIES as REPLAY_MAX_ENTRIES,
    SELFCHECK_PATHS as SELFCHECK_PATHS,
    STATIC_CLIENT_ID as STATIC_CLIENT_ID,
    SUBJECT as SUBJECT,
)
from owner_auth.provider import (
    _Replay as _Replay,
    LoopbackAwareClient as LoopbackAwareClient,
    OwnerAuth as OwnerAuth,
    OwnerAuthProvider as OwnerAuthProvider,
)
from owner_auth.consent import (
    _client_name as _client_name,
    _consent_endpoint as _consent_endpoint,
    _consent_get as _consent_get,
    _consent_post as _consent_post,
    _ended as _ended,
    _expired_page as _expired_page,
    _form_page as _form_page,
    _message_page as _message_page,
    _other_browser_page as _other_browser_page,
    _page as _page,
    _redirect as _redirect,
    _REDIRECT_HEADERS as _REDIRECT_HEADERS,
    _same_browser as _same_browser,
    _started as _started,
    _WRITE_STYLE as _WRITE_STYLE,
    consent_cookie as consent_cookie,
    consent_cookie_name as consent_cookie_name,
    HSTS_VALUE as HSTS_VALUE,
    WRITE_FIELD as WRITE_FIELD,
)
from owner_auth.asgi import (
    _content_length as _content_length,
    _origin_of as _origin_of,
    _registration_too_large as _registration_too_large,
    _replaying as _replaying,
    ConsentBrowserCookie as ConsentBrowserCookie,
    ISS_SUPPORTED as ISS_SUPPORTED,
    IssuerParameter as IssuerParameter,
    METADATA_PATH as METADATA_PATH,
    ORIGIN_LOG_MAX as ORIGIN_LOG_MAX,
    ORIGIN_REFUSED_BODY as ORIGIN_REFUSED_BODY,
    OriginCheck as OriginCheck,
    RegistrationFilter as RegistrationFilter,
)


# --- wiring ---------------------------------------------------------------------------


def build(
    config: AuthConfig, *, clock: Callable[[], float] = time.time, writes_offered: Optional[Callable[[], bool]] = None
) -> OwnerAuth:
    """Open the sign-in database and make the SDK settings and the provider.
    `clock` is for tests (a fake clock that starts at time.time()); so is `writes_offered`
    (default: PLAN_WRITES from the environment, read on every consent page)."""
    store = AuthStore(config.db_path, clock=clock)
    try:
        if store.owner_secret_changed(config.owner_secret):
            log.warning("sign-in: the owner secret changed; every sign-in was revoked")
        settings = AuthSettings(
            issuer_url=config.public_url,
            resource_server_url=config.resource_url,
            validate_token_resource=True,  # unset means False plus a warning (SDK/server/auth/settings.py)
            client_registration_options=ClientRegistrationOptions(
                enabled=True, valid_scopes=list(auth_config.VALID_SCOPES), default_scopes=list(auth_config.VALID_SCOPES)
            ),  # no client secret expiry (RG-3)
            revocation_options=RevocationOptions(enabled=True),
            required_scopes=None,
        )
        if str(settings.issuer_url) != config.public_url or str(settings.resource_server_url) != config.resource_url:
            raise RuntimeError(
                f"owner_auth: the SDK spells PUBLIC_URL {config.public_url} as {settings.issuer_url}; "
                "set PUBLIC_URL to that spelling"
            )
        provider = OwnerAuthProvider(config, store, writes_offered)
        clients, grants = store.counts()
        log.info("sign-in: database ready (%d clients, %d live grants)", clients, grants)
        return OwnerAuth(config=config, settings=settings, provider=provider)
    except BaseException:
        store.close()
        raise


def register_routes(app: Any, auth: OwnerAuth) -> None:
    """Add GET/POST /consent and the root resource metadata with app.custom_route.
    The SDK mounts custom routes after its own (lowlevel/server.py), so these
    cannot shadow /authorize, /token, /register, /revoke, /mcp or its documents."""
    app.custom_route(auth_config.CONSENT_PATH, methods=["GET", "POST"])(_consent_endpoint(auth))
    app.custom_route(auth_config.ROOT_PRM_PATH, methods=["GET"])(_root_resource_metadata(auth))


def asgi_middleware(auth: OwnerAuth) -> List[Tuple[type, Dict[str, Any]]]:
    """The ASGI middleware this sign-in needs, for mcp2_compat.set_asgi_middleware (first = outermost)."""
    return [
        (
            RegistrationFilter,
            {
                "allowed_grants": auth_config.GRANT_TYPES,
                "valid_scopes": auth_config.VALID_SCOPES,
                "max_body": REGISTRATION_MAX_BODY,
            },
        ),
        (OriginCheck, {"allowed": auth.config.allowed_origins, "enabled": auth.config.origin_check}),
        (IssuerParameter, {"issuer": auth.config.public_url, "consent_url": auth.config.consent_url}),
        (
            ConsentBrowserCookie,
            {"public_url": auth.config.public_url, "binding": auth.provider.browser_binding},
        ),
    ]


def _root_resource_metadata(auth: OwnerAuth) -> Endpoint:
    # The AuthSettings URLs keep their exact spelling (no trailing slash), so
    # this JSON equals the SDK's document at .../oauth-protected-resource/mcp.
    metadata = ProtectedResourceMetadata(
        resource=auth.settings.resource_server_url, authorization_servers=[auth.settings.issuer_url]
    )

    async def root_resource_metadata(request: Request) -> Response:
        return PydanticJSONResponse(content=metadata, headers={"Cache-Control": "public, max-age=3600"})

    return root_resource_metadata


# --- build-time check ----------------------------------------------------------------------------


@contextmanager
def _quiet() -> Iterator[None]:
    disabled = log.disabled
    log.disabled = True
    try:
        yield
    finally:
        log.disabled = disabled


def selfcheck() -> None:
    """The Docker build check: build a throwaway sign-in on a temporary database,
    serve it from a plain MCPServer, and check that every sign-in path is routed
    and that the SDK still has what this module relies on. No output on success,
    no network. Raises RuntimeError("owner_auth selfcheck: <what>")."""
    try:
        _selfcheck()
    except RuntimeError as exc:
        if str(exc).startswith("owner_auth selfcheck:"):
            raise
        raise RuntimeError(f"owner_auth selfcheck: {type(exc).__name__}: {exc}") from exc
    except Exception as exc:  # the build must fail with one clear line
        raise RuntimeError(f"owner_auth selfcheck: {type(exc).__name__}: {exc}") from exc


def _selfcheck() -> None:
    from mcp.server.mcpserver import MCPServer

    for name in ("validate_redirect_uri", "validate_scope"):
        if not callable(getattr(OAuthClientInformationFull, name, None)):
            raise RuntimeError(f"owner_auth selfcheck: OAuthClientInformationFull has no {name}()")
    with tempfile.TemporaryDirectory(prefix="owner-auth-selfcheck-") as tmp, _quiet():
        config = AuthConfig(
            public_url="https://selfcheck.invalid",
            owner_secret="selfcheck-" + secrets.token_urlsafe(24),
            db_path=os.path.join(tmp, "auth.sqlite"),
        )
        auth = build(config)
        try:
            wanted = [
                name
                for name, value in vars(OAuthAuthorizationServerProvider).items()
                if not name.startswith("_") and callable(value)
            ]
            missing = [name for name in wanted if not inspect.iscoroutinefunction(getattr(auth.provider, name, None))]
            if missing:
                raise RuntimeError(f"owner_auth selfcheck: the provider lacks {', '.join(missing)}")
            server = MCPServer("selfcheck", auth=auth.settings, auth_server_provider=auth.provider)
            register_routes(server, auth)
            app = server.streamable_http_app()
            routes = {getattr(route, "path", None): getattr(route, "methods", None) for route in app.routes}
            unrouted = [path for path in SELFCHECK_PATHS if path not in routes]
            if unrouted:
                raise RuntimeError(f"owner_auth selfcheck: not routed: {', '.join(unrouted)}")
            if not {"GET", "POST"} <= set(routes[auth_config.CONSENT_PATH] or ()):
                raise RuntimeError("owner_auth selfcheck: /consent does not take GET and POST")
        finally:
            auth.provider.store.close()
